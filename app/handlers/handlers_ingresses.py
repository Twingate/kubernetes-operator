import datetime as dt
import hashlib

import kopf
import kubernetes
from kopf import Body

from app.crds import ResourceType
from app.handlers.handlers_services import (
    ALLOWED_EXTRA_ANNOTATIONS,
    ChildOwnership,
    classify_child_ownership,
    create_or_replace_twingate_resource,
    k8s_delete_twingate_resource,
    k8s_get_twingate_resource,
    may_delete_child,
)

INGRESS_RESOURCE = ("networking.k8s.io", "v1", "ingresses")
ENABLED_ANNOTATION = "resource.twingate.com"

# Ingresses serve HTTP and HTTPS, so the generated Network resource opens both.
INGRESS_TCP_PORTS = (80, 443)

INGRESS_RESOURCE_SUFFIX = "-ingress-resource"
# Object names are DNS subdomains: at most 253 characters.
MAX_OBJECT_NAME_LENGTH = 253
NAME_HASH_LENGTH = 10

NO_ADDRESS_RETRY_DELAY = 30
# How long an annotated Ingress may go without a load balancer address before its
# TwingateResource is deleted. Without this, the Twingate Resource keeps the last
# address, which the cloud provider may since have given to something else. The
# grace period rides out controllers that clear the address briefly, e.g. while
# they restart.
NO_ADDRESS_GRACE_PERIOD = dt.timedelta(minutes=5)


class NoLoadBalancerAddressError(kopf.TemporaryError):
    """The Ingress has no load balancer address, either not yet or not anymore."""


def ingress_twingate_resource_name(ingress_name: str) -> str:
    """Name of the TwingateResource generated for an Ingress.

    A Service and an Ingress often share a name, and the Service flow already uses
    "<name>-resource", so the Ingress flow uses its own suffix. That doesn't rule out
    collisions (Service "web-ingress" vs Ingress "web"); the ownership check in
    create_or_replace_twingate_resource keeps them from clobbering each other.

    Ingress names can be up to 253 characters, so the suffix can overflow the limit.
    Such names are truncated and made unique with a hash of the full Ingress name.
    """
    name = f"{ingress_name}{INGRESS_RESOURCE_SUFFIX}"
    if len(name) <= MAX_OBJECT_NAME_LENGTH:
        return name

    digest = hashlib.sha256(ingress_name.encode()).hexdigest()[:NAME_HASH_LENGTH]
    keep = MAX_OBJECT_NAME_LENGTH - len(INGRESS_RESOURCE_SUFFIX) - NAME_HASH_LENGTH - 1
    # A DNS label can't end in "-" or ".", so trim those before adding "-<hash>".
    prefix = ingress_name[:keep].rstrip("-.")
    return f"{prefix}-{digest}{INGRESS_RESOURCE_SUFFIX}"


def ingress_load_balancer_address(ingress_body: Body) -> str | None:
    """Return the Ingress's load balancer address, or None while it's not ready.

    Prefers ``hostname`` over ``ip``: providers that publish a hostname (e.g. AWS
    ALB) keep it stable while the IPs behind it change.
    """
    load_balancer = ingress_body.status.get("loadBalancer") or {}
    lb_ingress = load_balancer.get("ingress") or []
    if not lb_ingress:
        return None

    first = lb_ingress[0]
    return first.get("hostname") or first.get("ip") or None


def ingress_to_twingate_resource(ingress_body: Body, namespace: str) -> dict:
    meta = ingress_body.metadata
    ingress_name = ingress_body.meta.name
    resource_object_name = ingress_twingate_resource_name(ingress_name)

    # Checked before the address, so a misconfigured Ingress fails right away
    # instead of waiting for a load balancer first.
    resource_type = meta.annotations.get("resource.twingate.com/type") or None
    if resource_type not in (None, ResourceType.NETWORK):
        raise kopf.PermanentError(
            f"Unsupported resource type {resource_type!r} for an Ingress; must be "
            f"{ResourceType.NETWORK.value!r}."
        )

    # The address always comes from the load balancer. There's deliberately no
    # annotation to override it: anyone who can edit an Ingress could then point
    # a Twingate Resource at any host or CIDR.
    address = ingress_load_balancer_address(ingress_body)
    if not address:
        raise NoLoadBalancerAddressError(
            f"Ingress '{ingress_name}' in namespace '{namespace}' has no load "
            "balancer address.",
            delay=NO_ADDRESS_RETRY_DELAY,
        )

    result: dict = {
        "apiVersion": "twingate.com/v1beta",
        "kind": "TwingateResource",
        "metadata": {
            "name": resource_object_name,
            "labels": dict(meta.labels),
        },
        "spec": {
            "name": resource_object_name,
            "address": address,
        },
    }

    for key, convert_f in ALLOWED_EXTRA_ANNOTATIONS:
        if value := meta.annotations.get(f"resource.twingate.com/{key}"):
            result["spec"][key] = convert_f(value)

    result["spec"]["protocols"] = {
        "allowIcmp": False,
        "tcp": {
            "policy": "RESTRICTED",
            "ports": [{"start": port, "end": port} for port in INGRESS_TCP_PORTS],
        },
        "udp": {"policy": "RESTRICTED", "ports": []},
    }

    return result


def _never(**_) -> bool:
    return False


# Kopf ignores `status` when diffing an object for update handlers, except for the
# fields some handler for the resource watches. This handler never runs: it only
# makes Kopf diff status.loadBalancer, so that `twingate_ingress_create`'s plain
# on.update also fires when only the load balancer address changes. Putting
# `on.field` on `twingate_ingress_create` itself would run it twice per change,
# since Kopf gives a field handler its own id and so doesn't deduplicate them.
@kopf.on.field(*INGRESS_RESOURCE, field="status.loadBalancer", when=_never)
def twingate_ingress_diff_load_balancer(**_):
    pass  # pragma: no cover


@kopf.on.resume(*INGRESS_RESOURCE, annotations={ENABLED_ANNOTATION: "true"})
@kopf.on.create(*INGRESS_RESOURCE, annotations={ENABLED_ANNOTATION: "true"})
@kopf.on.update(*INGRESS_RESOURCE, annotations={ENABLED_ANNOTATION: "true"})
def twingate_ingress_create(
    body,
    spec,
    namespace,
    meta,
    logger,
    reason,
    retry=0,
    runtime=dt.timedelta(0),
    **_,
):
    # Not the body: it carries every annotation (including other controllers'
    # config) and this runs every 30s while the Ingress has no address. Kopf's
    # logger already names the Ingress.
    logger.info("twingate_ingress_create (%s)", reason.value)

    kapi = kubernetes.client.CustomObjectsApi()
    try:
        resource_subobject = ingress_to_twingate_resource(body, namespace)
    except NoLoadBalancerAddressError:
        if runtime >= NO_ADDRESS_GRACE_PERIOD:
            delete_child_without_address(kapi, body, namespace, logger)
        raise
    kopf.adopt(resource_subobject)

    existing_resource_object = k8s_get_twingate_resource(
        namespace, resource_subobject["metadata"]["name"], kapi
    )
    create_or_replace_twingate_resource(
        kapi,
        namespace,
        resource_subobject,
        existing_resource_object,
        owner_body=body,
        logger=logger,
        event_reason=f"twingate_ingress_create ({reason.value})",
        retry=retry,
    )


def delete_child_without_address(
    kapi: kubernetes.client.CustomObjectsApi, body: Body, namespace: str, logger
) -> None:
    """Delete the TwingateResource of an Ingress that has lost its address.

    Called on every retry once the grace period is over, so it skips quietly
    (without an event) a child that's already being deleted or that this Ingress
    doesn't own. The create path recreates the child once an address is assigned.
    """
    name = ingress_twingate_resource_name(body.meta.name)
    existing = k8s_get_twingate_resource(namespace, name, kapi)
    if not existing or existing["metadata"].get("deletionTimestamp"):
        return
    if classify_child_ownership(existing, body) not in (
        ChildOwnership.OWNED,
        ChildOwnership.STALE,
    ):
        return

    logger.info("Deleting TwingateResource %s: Ingress has no address", name)
    k8s_delete_twingate_resource(kapi, namespace, existing)
    kopf.info(
        body,
        reason="twingate_ingress_create",
        message=f"Deleted TwingateResource {name}: Ingress has had no load balancer "
        f"address for over {NO_ADDRESS_GRACE_PERIOD}. It will be recreated once "
        "an address is assigned.",
    )


# Use Tuple for the field to properly escape dots in the annotation key.
@kopf.on.update(
    *INGRESS_RESOURCE,
    field=("metadata", "annotations", ENABLED_ANNOTATION),
    old="true",
)
def twingate_ingress_annotation_removed(body, spec, namespace, meta, logger, **_):
    logger.info("twingate_ingress_annotation_removed")

    resource_object_name = ingress_twingate_resource_name(body.meta.name)

    kapi = kubernetes.client.CustomObjectsApi()
    existing = k8s_get_twingate_resource(namespace, resource_object_name, kapi)
    if not existing:
        kopf.info(
            body,
            reason="twingate_ingress_annotation_removed",
            message=f"TwingateResource {resource_object_name} does not exist",
        )
        return

    if not may_delete_child(
        existing, body, logger, event_reason="twingate_ingress_annotation_removed"
    ):
        return

    logger.info("Deleting TwingateResource: %s", resource_object_name)
    k8s_delete_twingate_resource(kapi, namespace, existing)
    kopf.info(
        body,
        reason="twingate_ingress_annotation_removed",
        message=f"Deleted TwingateResource {resource_object_name}",
    )
