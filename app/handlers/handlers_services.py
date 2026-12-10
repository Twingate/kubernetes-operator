import json
from collections.abc import Callable
from enum import StrEnum
from typing import cast

import kopf
import kubernetes
from kopf import Body

from app.crds import ResourceType, TLSClientMode, TLSServerMode
from app.utils import to_bool


def k8s_get_twingate_resource(
    namespace: str, name: str, kapi: kubernetes.client.CustomObjectsApi | None = None
) -> dict | None:
    kapi = kapi or kubernetes.client.CustomObjectsApi()
    try:
        return cast(
            dict,
            kapi.get_namespaced_custom_object(
                "twingate.com", "v1beta", namespace, "twingateresources", name
            ),
        )
    except kubernetes.client.exceptions.ApiException as ex:
        if ex.status == 404:
            return None
        raise


def k8s_delete_twingate_resource(
    kapi: kubernetes.client.CustomObjectsApi, namespace: str, existing: dict
) -> None:
    """Delete exactly the TwingateResource we read, not one recreated since."""
    metadata = existing["metadata"]
    body = None
    if uid := metadata.get("uid"):
        body = kubernetes.client.V1DeleteOptions(
            preconditions=kubernetes.client.V1Preconditions(uid=uid)
        )
    kapi.delete_namespaced_custom_object(
        "twingate.com",
        "v1beta",
        namespace,
        "twingateresources",
        metadata["name"],
        body=body,
    )


class ChildOwnership(StrEnum):
    # An ownerReference has the owner's uid.
    OWNED = "owned"
    # An ownerReference has the owner's kind, API group and name but another uid: the
    # owner was deleted and recreated, and the child hasn't been garbage-collected yet.
    STALE = "stale"
    # Owned by some other object (e.g. a Service and an Ingress whose generated
    # names collide).
    FOREIGN = "foreign"
    # No ownerReferences, but GENERATED_FROM_ANNOTATION names an object with the
    # owner's kind, API group and name: its owner was deleted with
    # `--cascade=orphan`, which strips the reference, and has been recreated.
    ORPHANED = "orphaned"
    # No ownerReferences: created by hand, or released by `_release_service_ownership`.
    UNOWNED = "unowned"


# Ownership states in which the owner may replace or delete the child.
MANAGEABLE_OWNERSHIP = (
    ChildOwnership.OWNED,
    ChildOwnership.STALE,
    ChildOwnership.ORPHANED,
)

OWNERSHIP_CONFLICT_RETRY_DELAY = 300

# Records which object a TwingateResource was generated from, as "<Kind>/<name>" or
# "<Kind>.<group>/<name>". Unlike an ownerReference it survives orphan deletion, so a
# recreated owner can adopt its child, while a hand-made TwingateResource (which
# lacks it) is still never taken over. It's under Kopf's storage prefix (see
# main.py), so Kopf leaves it out of the TwingateResource's diff, and setting it
# doesn't trigger the TwingateResource update handler.
GENERATED_FROM_ANNOTATION = "twingate.com/generated-from"


def api_group(api_version: str | None) -> str:
    """Return the API group of an apiVersion: "networking.k8s.io/v1" → "networking.k8s.io"."""
    if not api_version or "/" not in api_version:
        return ""
    return api_version.split("/", 1)[0]


def _is_same_owner_identity(ref: dict, owner_body: Body) -> bool:
    return (
        ref.get("kind") == owner_body.get("kind")
        and api_group(ref.get("apiVersion")) == api_group(owner_body.get("apiVersion"))
        and ref.get("name") == owner_body.meta.name
    )


def owner_identity(owner_body: Body) -> str:
    """The owner as GENERATED_FROM_ANNOTATION records it, e.g. "Ingress.networking.k8s.io/web"."""
    kind = owner_body.get("kind")
    group = api_group(owner_body.get("apiVersion"))
    kind_and_group = f"{kind}.{group}" if group else kind
    return f"{kind_and_group}/{owner_body.meta.name}"


def classify_child_ownership(child: dict, owner_body: Body) -> ChildOwnership:
    metadata = child.get("metadata", {})
    refs = metadata.get("ownerReferences") or []
    if not refs:
        generated_from = (metadata.get("annotations") or {}).get(
            GENERATED_FROM_ANNOTATION
        )
        if generated_from == owner_identity(owner_body):
            return ChildOwnership.ORPHANED
        return ChildOwnership.UNOWNED

    owner_uid = owner_body.meta.uid
    if owner_uid and any(ref.get("uid") == owner_uid for ref in refs):
        return ChildOwnership.OWNED
    if any(_is_same_owner_identity(ref, owner_body) for ref in refs):
        return ChildOwnership.STALE
    return ChildOwnership.FOREIGN


def describe_owners(child: dict) -> str:
    refs = child.get("metadata", {}).get("ownerReferences") or []
    if not refs:
        return "no owner"
    return ", ".join(f"{ref.get('kind')} {ref.get('name')!r}" for ref in refs)


def ensure_child_ownership(child: dict, owner_body: Body) -> ChildOwnership:
    """Return OWNED, STALE or ORPHANED; refuse to touch a TwingateResource we don't own.

    Raises ``kopf.TemporaryError`` (not permanent) because the conflict usually clears
    without the owner changing: the other owner is deleted, its annotation removed, or
    the TwingateResource deleted by hand.
    """
    ownership = classify_child_ownership(child, owner_body)
    if ownership in MANAGEABLE_OWNERSHIP:
        return ownership

    name = child["metadata"]["name"]
    owner_desc = f"{owner_body.get('kind')} {owner_body.meta.name!r}"
    if ownership == ChildOwnership.UNOWNED:
        hint = (
            f"delete it, or add an ownerReference to {owner_desc} "
            f"(uid {owner_body.meta.uid}) to let the operator manage it."
        )
    else:
        hint = "rename one of them, or delete the TwingateResource."
    raise kopf.TemporaryError(
        f"TwingateResource {name!r} already exists and is not owned by {owner_desc} "
        f"(it has {describe_owners(child)}); leaving it unchanged. To resolve, {hint}",
        delay=OWNERSHIP_CONFLICT_RETRY_DELAY,
    )


def raise_if_terminating(child: dict, *, retry: int) -> None:
    """Wait for a TwingateResource that is being deleted to go away.

    A terminating object can't be revived, and its finalizer is deprovisioning the
    Twingate Resource, so the retry creates a fresh one once it's gone.
    """
    metadata = child.get("metadata", {})
    if not metadata.get("deletionTimestamp"):
        return

    raise kopf.TemporaryError(
        f"TwingateResource {metadata.get('name')!r} is being deleted (finalizers: "
        f"{metadata.get('finalizers') or []}); will recreate it once it is gone.",
        delay=min(10 * (retry + 1), 60),
    )


def may_delete_child(
    child: dict, owner_body: Body, logger, *, event_reason: str
) -> bool:
    """Whether ``owner_body`` may delete ``child`` when its annotation is removed.

    Skips (with an event) a child that is already being deleted, or one that belongs
    to another object or to no one.
    """
    name = child["metadata"]["name"]
    if child["metadata"].get("deletionTimestamp"):
        kopf.info(
            owner_body,
            reason=event_reason,
            message=f"TwingateResource {name} is already being deleted",
        )
        return False

    ownership = classify_child_ownership(child, owner_body)
    if ownership in MANAGEABLE_OWNERSHIP:
        return True

    logger.warning(
        "Not deleting TwingateResource %s: owned by %s, not this %s",
        name,
        describe_owners(child),
        owner_body.get("kind"),
    )
    kopf.info(
        owner_body,
        reason=event_reason,
        message=f"Not deleting TwingateResource {name}: owned by "
        f"{describe_owners(child)}, not this {owner_body.get('kind')}",
    )
    return False


def merge_owner_references(refs: list[dict], owner_body: Body) -> list[dict]:
    """Point the owner's reference at its current uid, keeping all other references.

    Every reference with the owner's kind, API group and name (any uid) is replaced by
    one fresh reference in the first matching position. Swapping rather than appending
    matters: the API server rejects two references with ``controller: true``.
    """
    owner_ref = dict(kopf.build_owner_reference(owner_body))
    result: list[dict] = []
    inserted = False
    for ref in refs:
        if _is_same_owner_identity(ref, owner_body):
            if not inserted:
                result.append(owner_ref)
                inserted = True
        else:
            result.append(ref)
    if not inserted:
        result.append(owner_ref)
    return result


ALLOWED_EXTRA_ANNOTATIONS: list[tuple[str, Callable]] = [
    ("name", str),
    ("alias", str),
    ("isBrowserShortcutEnabled", to_bool),
    ("securityPolicyId", str),
    ("isVisible", to_bool),
    ("syncLabels", to_bool),
    ("type", str),
]
GATEWAY_NAME_ANNOTATION = "resource.twingate.com/gatewayName"
GATEWAY_NAMESPACE_ANNOTATION = "resource.twingate.com/gatewayNamespace"
DOWNSTREAM_PORT_ANNOTATION = "resource.twingate.com/downstreamPort"
DOWNSTREAM_TLS_MODE_ANNOTATION = "resource.twingate.com/downstreamTLSMode"
UPSTREAM_PORT_ANNOTATION = "resource.twingate.com/upstreamPort"
UPSTREAM_TLS_MODE_ANNOTATION = "resource.twingate.com/upstreamTLSMode"
REQUEST_HEADER_REWRITES_ANNOTATION = "resource.twingate.com/requestHeaderRewrites"


def service_to_twingate_resource(service_body: Body, namespace: str) -> dict:
    meta = service_body.metadata
    service_name = service_body.meta.name
    resource_object_name = f"{service_name}-resource"

    result: dict = {
        "apiVersion": "twingate.com/v1beta",
        "kind": "TwingateResource",
        "metadata": {
            "name": resource_object_name,
            "labels": dict(meta.labels),
        },
        "spec": {
            "name": resource_object_name,
            "address": f"{service_name}.{namespace}.svc.cluster.local",
        },
    }

    for key, convert_f in ALLOWED_EXTRA_ANNOTATIONS:
        if value := meta.annotations.get(f"resource.twingate.com/{key}"):
            result["spec"][key] = convert_f(value)

    match result["spec"].get("type"):
        case ResourceType.WEB_APP:
            result["spec"] |= web_app_spec(service_body, namespace)
        case None | ResourceType.NETWORK:
            result["spec"]["protocols"] = network_protocols(service_body)
        case unsupported:
            raise kopf.PermanentError(
                f"Unsupported resource type {unsupported!r}; must be one of "
                f"{[ResourceType.NETWORK.value, ResourceType.WEB_APP.value]}."
            )

    return result


def web_app_spec(service_body: Body, namespace: str) -> dict:
    meta = service_body.metadata
    spec = service_body.spec
    service_name = service_body.meta.name

    if not (gateway_name := meta.annotations.get(GATEWAY_NAME_ANNOTATION)):
        raise kopf.PermanentError(
            f"{GATEWAY_NAME_ANNOTATION} annotation is required for WebApp resources."
        )

    tcp_ports = [
        port_obj["port"]
        for port_obj in spec.get("ports", [])
        if port_obj.get("protocol", "TCP") == "TCP"
    ]

    # downstream is the client-facing port and is arbitrary, so an explicit value
    # is not constrained to the Service's ports; it defaults to the Service's port.
    if downstream_port := meta.annotations.get(DOWNSTREAM_PORT_ANNOTATION):
        downstream = parse_port_annotation(DOWNSTREAM_PORT_ANNOTATION, downstream_port)
    else:
        downstream = default_service_port(
            tcp_ports, DOWNSTREAM_PORT_ANNOTATION, service_name
        )

    # upstream is the Service's target port, so an explicit value must match a port
    # the Service exposes; it defaults to the Service's port.
    if upstream_port := meta.annotations.get(UPSTREAM_PORT_ANNOTATION):
        upstream = parse_port_annotation(UPSTREAM_PORT_ANNOTATION, upstream_port)
        if upstream not in tcp_ports:
            raise kopf.PermanentError(
                f"{UPSTREAM_PORT_ANNOTATION} annotation ({upstream}) must match a "
                f"TCP port exposed by the Service {service_name}."
            )
    else:
        upstream = default_service_port(
            tcp_ports, UPSTREAM_PORT_ANNOTATION, service_name
        )

    result: dict = {
        "gatewayRef": {
            "name": gateway_name,
            "namespace": meta.annotations.get(GATEWAY_NAMESPACE_ANNOTATION, namespace),
        },
        "downstream": {"port": downstream},
        "upstream": {"port": upstream},
    }

    if downstream_tls_mode := meta.annotations.get(DOWNSTREAM_TLS_MODE_ANNOTATION):
        result["downstream"]["tlsMode"] = parse_tls_mode_annotation(
            DOWNSTREAM_TLS_MODE_ANNOTATION, downstream_tls_mode, TLSServerMode
        )

    if upstream_tls_mode := meta.annotations.get(UPSTREAM_TLS_MODE_ANNOTATION):
        result["upstream"]["tlsMode"] = parse_tls_mode_annotation(
            UPSTREAM_TLS_MODE_ANNOTATION, upstream_tls_mode, TLSClientMode
        )

    if rewrites := meta.annotations.get(REQUEST_HEADER_REWRITES_ANNOTATION):
        invalid_msg = (
            f"{REQUEST_HEADER_REWRITES_ANNOTATION} annotation must be a JSON "
            "object mapping header names to string values."
        )
        try:
            parsed = json.loads(rewrites)
        except json.JSONDecodeError as ex:
            raise kopf.PermanentError(invalid_msg) from ex

        if not isinstance(parsed, dict) or not all(
            isinstance(value, str) for value in parsed.values()
        ):
            raise kopf.PermanentError(invalid_msg)

        result["requestHeaderRewrites"] = [
            {"name": name, "value": value} for name, value in parsed.items()
        ]

    return result


# Only Network resources use port-based protocols. WebApp resources configure
# upstream/downstream on the gateway instead.
def network_protocols(service_body: Body) -> dict:
    protocols: dict = {
        "allowIcmp": False,
        "tcp": {"policy": "RESTRICTED", "ports": []},
        "udp": {"policy": "RESTRICTED", "ports": []},
    }
    for port_obj in service_body.spec.get("ports", []):
        port = port_obj["port"]
        protocol = port_obj.get("protocol", "TCP")
        if protocol == "TCP":
            protocols["tcp"]["ports"].append({"start": port, "end": port})
        elif protocol == "UDP":
            protocols["udp"]["ports"].append({"start": port, "end": port})
    return protocols


def default_service_port(
    tcp_ports: list[int], annotation: str, service_name: str
) -> int:
    if len(tcp_ports) != 1:
        raise kopf.PermanentError(
            f"{annotation} annotation is required for WebApp resources unless the "
            f"Service {service_name} exposes exactly one TCP port."
        )
    return tcp_ports[0]


def parse_port_annotation(annotation: str, value: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise kopf.PermanentError(
            f"{annotation} annotation must be an integer."
        ) from None


def parse_tls_mode_annotation[T: StrEnum](
    annotation: str, value: str, mode_enum: type[T]
) -> T:
    try:
        return mode_enum(value)
    except ValueError:
        raise kopf.PermanentError(
            f"{annotation} annotation must be one of {[m.value for m in mode_enum]}."
        ) from None


@kopf.on.resume("service", annotations={"resource.twingate.com": "true"})
@kopf.on.create("service", annotations={"resource.twingate.com": "true"})
@kopf.on.update("service", annotations={"resource.twingate.com": "true"})
def twingate_service_create(body, spec, namespace, meta, logger, reason, retry=0, **_):
    logger.info("twingate_service_create: %s", body)

    resource_subobject = service_to_twingate_resource(body, namespace)
    kopf.adopt(resource_subobject)

    resource_object_name = resource_subobject["metadata"]["name"]

    kapi = kubernetes.client.CustomObjectsApi()
    existing_resource_object = k8s_get_twingate_resource(
        namespace, resource_object_name, kapi
    )
    create_or_replace_twingate_resource(
        kapi,
        namespace,
        resource_subobject,
        existing_resource_object,
        owner_body=body,
        logger=logger,
        event_reason=f"twingate_service_create ({reason.value})",
        retry=retry,
    )


def create_or_replace_twingate_resource(
    kapi: kubernetes.client.CustomObjectsApi,
    namespace: str,
    resource_subobject: dict,
    existing_resource_object: dict | None,
    *,
    owner_body: Body,
    logger,
    event_reason: str,
    retry: int = 0,
) -> None:
    """Create a generated child TwingateResource, or replace the existing one.

    Only a child owned by ``owner_body`` is replaced, or one left over from a previous
    owner of the same kind and name (deleted and recreated, possibly with
    ``--cascade=orphan``), which is taken over in place. Replacing keeps the existing
    ``spec.id`` so the child stays bound to the Twingate Resource it already
    provisioned.
    """
    resource_object_name = resource_subobject["metadata"]["name"]
    generated_from = owner_identity(owner_body)
    resource_subobject["metadata"].setdefault("annotations", {})[
        GENERATED_FROM_ANNOTATION
    ] = generated_from

    if not existing_resource_object:
        try:
            api_response = kapi.create_namespaced_custom_object(
                "twingate.com",
                "v1beta",
                namespace,
                "twingateresources",
                resource_subobject,
            )
        except kubernetes.client.exceptions.ApiException as ex:
            if ex.status == 409:
                raise kopf.TemporaryError(
                    f"TwingateResource {resource_object_name} was created "
                    "concurrently; retrying.",
                    delay=1,
                ) from ex
            raise
        logger.info("create_namespaced_custom_object response: %s", api_response)
        kopf.info(
            owner_body,
            reason=event_reason,
            message=f"Created TwingateResource {resource_object_name}",
        )
        return

    # Order matters: a terminating child is waited out whoever owns it, and the
    # ownership check runs before anything that writes or deletes.
    raise_if_terminating(existing_resource_object, retry=retry)
    ownership = ensure_child_ownership(existing_resource_object, owner_body)
    delete_if_resource_type_changes(
        kapi,
        namespace,
        existing_resource_object,
        resource_subobject,
        owner_body,
        logger,
        event_reason=event_reason,
    )

    logger.info("TwingateResource already exists: %s", existing_resource_object)
    existing_id = existing_resource_object["spec"].get("id")
    existing_resource_object["spec"] = {
        **({"id": existing_id} if existing_id else {}),
        **resource_subobject["spec"],
    }
    metadata = existing_resource_object["metadata"]
    metadata["labels"] = resource_subobject["metadata"]["labels"]
    metadata.setdefault("annotations", {})[GENERATED_FROM_ANNOTATION] = generated_from
    previous_owners = describe_owners(existing_resource_object)
    metadata["ownerReferences"] = merge_owner_references(
        metadata.get("ownerReferences") or [], owner_body
    )
    try:
        # Carries the resourceVersion we read, so a concurrent delete or GC makes
        # this fail (409/404) instead of updating a dying object.
        kapi.replace_namespaced_custom_object(
            "twingate.com",
            "v1beta",
            namespace,
            "twingateresources",
            resource_object_name,
            existing_resource_object,
        )
    except kubernetes.client.exceptions.ApiException as ex:
        if ex.status in (404, 409):
            raise kopf.TemporaryError(
                f"TwingateResource {resource_object_name} changed while updating it; "
                "retrying.",
                delay=1,
            ) from ex
        raise

    if ownership == ChildOwnership.STALE:
        logger.info(
            "Adopted TwingateResource %s from previous owner (%s)",
            resource_object_name,
            previous_owners,
        )
        message = (
            f"Adopted TwingateResource {resource_object_name} from previous "
            f"{previous_owners}"
        )
    elif ownership == ChildOwnership.ORPHANED:
        logger.info(
            "Adopted orphaned TwingateResource %s generated from %s",
            resource_object_name,
            generated_from,
        )
        message = (
            f"Adopted orphaned TwingateResource {resource_object_name}, generated "
            f"from {generated_from}"
        )
    else:
        message = f"Updated TwingateResource {resource_object_name}"
    kopf.info(owner_body, reason=event_reason, message=message)


def delete_if_resource_type_changes(
    kapi: kubernetes.client.CustomObjectsApi,
    namespace: str,
    existing_resource_object: dict,
    new_resource_object: dict,
    owner_body: Body,
    logger,
    *,
    event_reason: str = "twingate_service_create",
) -> None:
    """Delete a generated TwingateResource whose type no longer matches its owner's.

    ``spec.type`` is immutable, so the type change is applied by deleting the Resource
    and raising ``kopf.TemporaryError`` so a later retry registers the replacement.
    Callers must check ownership first.
    """
    resource_object_name = existing_resource_object["metadata"]["name"]
    existing_type = existing_resource_object["spec"].get("type", ResourceType.NETWORK)
    new_type = new_resource_object["spec"].get("type", ResourceType.NETWORK)
    if existing_type == new_type:
        return

    logger.info(
        "Deleting TwingateResource %s to recreate it as %s",
        resource_object_name,
        new_type,
    )
    k8s_delete_twingate_resource(kapi, namespace, existing_resource_object)
    kopf.warn(
        owner_body,
        reason=event_reason,
        message=f"Recreating TwingateResource {resource_object_name} as {new_type}: "
        "the Twingate Resource is deprovisioned and recreated with a new ID, and group "
        "access is re-granted on the next TwingateResourceAccess reconcile",
    )
    raise kopf.TemporaryError(
        f"Deleting TwingateResource {resource_object_name} to recreate it as "
        f"{new_type}.",
        delay=5,
    )


# Use Tuple for the field to properly escape dots in the annotation key.
@kopf.on.update(
    "service", field=("metadata", "annotations", "resource.twingate.com"), old="true"
)
def twingate_service_annotation_removed(body, spec, namespace, meta, logger, **_):
    logger.info("twingate_service_annotation_removed: %s", spec)

    resource_object_name = f"{body.meta.name}-resource"

    kapi = kubernetes.client.CustomObjectsApi()
    if existing_resource_object := k8s_get_twingate_resource(
        namespace, resource_object_name, kapi
    ):
        if not may_delete_child(
            existing_resource_object,
            body,
            logger,
            event_reason="twingate_service_annotation_removed",
        ):
            return

        # In v2 the Gateway chart drops these annotations and declares the
        # TwingateResource itself, so deleting here would deprovision the backend
        # Resource mid-upgrade. Leave it for the v2 chart to adopt. Deleting the Service
        # outright is unaffected: the owner reference still garbage-collects the object.
        if existing_resource_object["spec"].get("type") == ResourceType.KUBERNETES:
            logger.warning(
                "Not deleting TwingateResource %s: Kubernetes Resources are migrated to "
                "TwingateGateway in v2. Delete it explicitly to deprovision.",
                resource_object_name,
            )
            kopf.info(
                body,
                reason="twingate_service_annotation_removed",
                message=f"Kept Kubernetes TwingateResource {resource_object_name} "
                "for migration to TwingateGateway",
            )
            return

        logger.info("Deleting TwingateResource: %s", existing_resource_object)
        k8s_delete_twingate_resource(kapi, namespace, existing_resource_object)
        kopf.info(
            body,
            reason="twingate_service_annotation_removed",
            message=f"Deleted TwingateResource {resource_object_name}",
        )
        return

    kopf.info(
        body,
        reason="twingate_service_annotation_removed",
        message=f"TwingateResource {resource_object_name} does not exist",
    )
