"""Integration tests for ownership of TwingateResources generated from Services/Ingresses.

The operator only replaces or deletes a generated TwingateResource that its owner
(Service or Ingress) owns, or one left over from a previous owner of the same kind and
name. Anything else (a child of another object whose name collides, or a hand-made
TwingateResource) is left untouched, and the owner's handler retries with an
explanation. A child that is being deleted is waited out and then recreated.

Cases:

- ``test_service_and_ingress_children_do_not_collide``: Service ``<n>-ingress`` and
  Ingress ``<n>`` both map to ``<n>-ingress-resource``. The Service creates it, and
  the Ingress refuses to touch it.
- ``test_existing_resource_not_taken_over``: a hand-made TwingateResource with a
  child's name is not modified by a Service/Ingress.
- ``test_annotation_removal_keeps_resource_it_does_not_own``: a Service/Ingress
  creates its child, which then loses its owner reference or gets another owner.
  Removing the annotation runs the annotation-removed handler, which leaves the
  child alone and says so in an event.
- ``test_orphaned_resource_adopted``: deleting a Service/Ingress with
  ``--cascade=orphan`` leaves its child with no owner; the recreated owner adopts it
  in place (same ``spec.id``), and removing the annotation then deletes it.
- ``test_service_recreated_while_resource_terminating``: a test finalizer holds the old
  child in Terminating; the recreated Service waits, then creates a new child it owns.
- ``test_service_force_replaced_keeps_resource``: ``kubectl replace --force`` on the
  Service; the child ends up owned by the new Service and stays.
"""

import contextlib
import subprocess
import time

import orjson as json
import pytest

from tests_integration.utils import (
    WAIT_OBJECT_TIMEOUT,
    kubectl,
    kubectl_create,
    kubectl_create_ingress_with_load_balancer,
    kubectl_delete_wait,
    kubectl_get,
    kubectl_patch,
    kubectl_wait_object,
    kubectl_wait_object_handler_success,
    poll_until,
)

ENABLED_ANNOTATION = "resource.twingate.com"
LAST_HANDLED_ANNOTATION = "twingate.com/last-handled-configuration"
GENERATED_FROM_ANNOTATION = "twingate.com/generated-from"
HOLD_FINALIZER = "test.twingate.com/hold"

# No IngressClass by this name exists, so no ingress controller touches the Ingress.
NO_CONTROLLER_INGRESS_CLASS = "twingate-operator-integration-test"


def service_manifest(name: str, *, annotations: dict[str, str] | None = None) -> str:
    return json.dumps(
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": name,
                "annotations": {ENABLED_ANNOTATION: "true", **(annotations or {})},
            },
            "spec": {
                "selector": {"app.kubernetes.io/name": name},
                "ports": [{"name": "http", "protocol": "TCP", "port": 80}],
            },
        }
    ).decode()


def ingress_manifest(name: str) -> str:
    return json.dumps(
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "Ingress",
            "metadata": {
                "name": name,
                "annotations": {ENABLED_ANNOTATION: "true"},
            },
            "spec": {
                "ingressClassName": NO_CONTROLLER_INGRESS_CLASS,
                "defaultBackend": {"service": {"name": name, "port": {"number": 80}}},
            },
        }
    ).decode()


def configmap_manifest(name: str) -> str:
    return json.dumps(
        {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name}}
    ).decode()


def handmade_resource_manifest(name: str, address: str) -> str:
    return json.dumps(
        {
            "apiVersion": "twingate.com/v1beta",
            "kind": "TwingateResource",
            "metadata": {"name": name},
            "spec": {"name": name, "address": address},
        }
    ).decode()


def owners(obj: dict) -> list[tuple[str, str, str]]:
    return [
        (ref["kind"], ref["name"], ref["uid"])
        for ref in obj["metadata"].get("ownerReferences", [])
    ]


def wait_progress_message(kind: str, name: str, handler: str, text: str) -> dict:
    """Wait until Kopf's progress annotation for ``handler`` mentions ``text``."""
    annotation = f"twingate.com/{handler}"
    return kubectl_wait_object(
        kind,
        name,
        lambda o: text in o["metadata"].get("annotations", {}).get(annotation, ""),
        description=f"{handler} progress mentioning {text!r}",
    )


def release_hold(resource_name: str) -> None:
    """Remove the test's finalizer from a TwingateResource, if it has it.

    Only ``HOLD_FINALIZER`` is removed: dropping the operator's own finalizer would
    let the object go without its delete handler, leaking the backend Resource.
    """
    try:
        tgr = kubectl_get("twingateresource", resource_name)
    except subprocess.CalledProcessError:
        return  # already gone
    finalizers = tgr["metadata"].get("finalizers", [])
    if HOLD_FINALIZER not in finalizers:
        return
    path = f"/metadata/finalizers/{finalizers.index(HOLD_FINALIZER)}"
    # "test" makes the patch fail, not remove another finalizer, if the list
    # changed since the read.
    kubectl_patch(
        f"twingateresource/{resource_name}",
        [
            {"op": "test", "path": path, "value": HOLD_FINALIZER},
            {"op": "remove", "path": path},
        ],
        "json",
    )


def wait_handled_with_annotation(kind: str, name: str) -> dict:
    """Wait until Kopf has finished handling ``kind/name`` with the annotation on.

    The annotation-removed handlers only run when the configuration Kopf last
    handled had ``resource.twingate.com: "true"``. Removing the annotation before
    then runs no handler at all, so nothing would be tested.
    """

    def _handled(obj: dict) -> bool:
        essence = obj["metadata"].get("annotations", {}).get(LAST_HANDLED_ANNOTATION)
        if not essence:
            return False
        annotations = json.loads(essence).get("metadata", {}).get("annotations", {})
        return annotations.get(ENABLED_ANNOTATION) == "true"

    return kubectl_wait_object(
        kind, name, _handled, description="a handled configuration with the annotation"
    )


def wait_event(kind: str, name: str, message_prefix: str) -> dict:
    """Wait for an event on ``kind/name`` whose message starts with the prefix."""

    def _find() -> dict | None:
        result = kubectl(
            "get events -o json --field-selector "
            f"involvedObject.kind={kind},involvedObject.name={name}"
        )
        for event in json.loads(result.stdout)["items"]:
            if (event.get("message") or "").startswith(message_prefix):
                return event
        return None

    return poll_until(
        _find, timeout=WAIT_OBJECT_TIMEOUT, description=f"event {message_prefix!r}"
    )


def remove_annotation(kind: str, name: str) -> None:
    kubectl_patch(
        f"{kind}/{name}",
        [{"op": "remove", "path": "/metadata/annotations/resource.twingate.com"}],
        "json",
    )


def assert_unchanged_for(kind: str, name: str, expected: dict, seconds: float) -> None:
    """Assert ``kind/name`` keeps ``expected``'s uid, spec and owners for a while."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        current = kubectl_get(kind, name)
        assert current["metadata"]["uid"] == expected["metadata"]["uid"]
        assert current["spec"] == expected["spec"]
        assert owners(current) == owners(expected)
        time.sleep(2)


def test_service_and_ingress_children_do_not_collide(run_kopf, random_name_generator):
    base = random_name_generator("test-own")
    service_name = f"{base}-ingress"
    ingress_name = base
    # Both flows generate this name: "<svc>-resource" and "<ingress>-ingress-resource".
    resource_name = f"{base}-ingress-resource"

    with run_kopf(
        enable_connector_reconciler=False, enable_group_reconciler=False
    ) as runner:
        try:
            kubectl_create(service_manifest(service_name))
            service = kubectl_get("service", service_name)
            tgr = kubectl_wait_object_handler_success(
                "twingateresource", resource_name, "twingate_resource_create"
            )
            assert owners(tgr) == [
                ("Service", service_name, service["metadata"]["uid"])
            ]

            # The Ingress finds a child it doesn't own and leaves it alone.
            kubectl_create_ingress_with_load_balancer(
                ingress_manifest(ingress_name),
                {"hostname": f"{ingress_name}.example.com"},
            )
            wait_progress_message(
                "ingress",
                ingress_name,
                "twingate_ingress_create",
                "is not owned by Ingress",
            )
            assert_unchanged_for("twingateresource", resource_name, tgr, seconds=10)

            # The Service still manages it.
            remove_annotation("service", service_name)
            kubectl_delete_wait(
                "twingateresource", resource_name, perform_deletion=False
            )
        finally:
            kubectl(f"delete ingress {ingress_name} --ignore-not-found")
            kubectl(f"delete service {service_name} --ignore-not-found")

    assert runner.exception is None
    assert runner.exit_code == 0


@pytest.mark.parametrize("owner_kind", ["service", "ingress"])
def test_existing_resource_not_taken_over(run_kopf, random_name_generator, owner_kind):
    owner_name = random_name_generator("test-own")
    if owner_kind == "service":
        resource_name = f"{owner_name}-resource"
        owner_manifest = service_manifest(owner_name)
        handler = "twingate_service_create"
        expected_kind = "Service"
    else:
        resource_name = f"{owner_name}-ingress-resource"
        owner_manifest = ingress_manifest(owner_name)
        handler = "twingate_ingress_create"
        expected_kind = "Ingress"

    with run_kopf(
        enable_connector_reconciler=False, enable_group_reconciler=False
    ) as runner:
        try:
            kubectl_create(
                handmade_resource_manifest(resource_name, "handmade.example.com")
            )
            tgr = kubectl_wait_object_handler_success(
                "twingateresource", resource_name, "twingate_resource_create"
            )

            if owner_kind == "ingress":
                kubectl_create_ingress_with_load_balancer(
                    owner_manifest, {"hostname": f"{owner_name}.example.com"}
                )
            else:
                kubectl_create(owner_manifest)
            wait_progress_message(
                owner_kind,
                owner_name,
                handler,
                f"is not owned by {expected_kind}",
            )
            assert_unchanged_for("twingateresource", resource_name, tgr, seconds=10)
        finally:
            kubectl(f"delete {owner_kind} {owner_name} --ignore-not-found")

    assert runner.exception is None
    assert runner.exit_code == 0


@pytest.mark.parametrize("new_owner", ["none", "configmap"])
@pytest.mark.parametrize("owner_kind", ["service", "ingress"])
def test_annotation_removal_keeps_resource_it_does_not_own(
    run_kopf, random_name_generator, owner_kind, new_owner
):
    owner_name = random_name_generator("test-own")
    configmap_name = f"{owner_name}-owner"
    if owner_kind == "service":
        resource_name = f"{owner_name}-resource"
        expected_kind = "Service"
    else:
        resource_name = f"{owner_name}-ingress-resource"
        expected_kind = "Ingress"

    with run_kopf(
        enable_connector_reconciler=False, enable_group_reconciler=False
    ) as runner:
        try:
            if owner_kind == "ingress":
                kubectl_create_ingress_with_load_balancer(
                    ingress_manifest(owner_name),
                    {"hostname": f"{owner_name}.example.com"},
                )
            else:
                kubectl_create(service_manifest(owner_name))
            kubectl_wait_object_handler_success(
                "twingateresource", resource_name, "twingate_resource_create"
            )
            wait_handled_with_annotation(owner_kind, owner_name)

            # The child stops being this owner's: it's released (no owner reference,
            # and no record of what it was generated from, like a hand-made one),
            # or its owner reference is replaced with another object's.
            refs = []
            if new_owner == "configmap":
                kubectl_create(configmap_manifest(configmap_name))
                configmap = kubectl_get("configmap", configmap_name)
                refs = [
                    {
                        "apiVersion": "v1",
                        "kind": "ConfigMap",
                        "name": configmap_name,
                        "uid": configmap["metadata"]["uid"],
                    }
                ]
            metadata: dict = {"ownerReferences": refs}
            if new_owner == "none":
                metadata["annotations"] = {GENERATED_FROM_ANNOTATION: None}
            kubectl_patch(f"twingateresource/{resource_name}", {"metadata": metadata})
            tgr = kubectl_get("twingateresource", resource_name)

            # The annotation-removed handler runs, and leaves the child alone.
            remove_annotation(owner_kind, owner_name)
            wait_event(
                expected_kind,
                owner_name,
                f"Not deleting TwingateResource {resource_name}",
            )
            assert_unchanged_for("twingateresource", resource_name, tgr, seconds=10)
        finally:
            kubectl(f"delete {owner_kind} {owner_name} --ignore-not-found")
            # Garbage collection then deletes the child it owns.
            kubectl(f"delete configmap {configmap_name} --ignore-not-found")

    assert runner.exception is None
    assert runner.exit_code == 0


@pytest.mark.parametrize("owner_kind", ["service", "ingress"])
def test_orphaned_resource_adopted(run_kopf, random_name_generator, owner_kind):
    owner_name = random_name_generator("test-own")
    if owner_kind == "service":
        resource_name = f"{owner_name}-resource"
        expected_kind = "Service"
    else:
        resource_name = f"{owner_name}-ingress-resource"
        expected_kind = "Ingress"

    def create_owner() -> dict:
        if owner_kind == "ingress":
            kubectl_create_ingress_with_load_balancer(
                ingress_manifest(owner_name),
                {"hostname": f"{owner_name}.example.com"},
            )
        else:
            kubectl_create(service_manifest(owner_name))
        return kubectl_get(owner_kind, owner_name)

    with run_kopf(
        enable_connector_reconciler=False, enable_group_reconciler=False
    ) as runner:
        try:
            create_owner()
            tgr = kubectl_wait_object_handler_success(
                "twingateresource", resource_name, "twingate_resource_create"
            )

            # Orphan deletion strips the owner reference instead of deleting the child.
            kubectl(f"delete {owner_kind} {owner_name} --cascade=orphan")
            kubectl_delete_wait(owner_kind, owner_name, perform_deletion=False)
            kubectl_wait_object(
                "twingateresource",
                resource_name,
                lambda o: not o["metadata"].get("ownerReferences"),
                description="the child to lose its owner reference",
            )

            # The recreated owner adopts the same child, still bound to its
            # Twingate Resource.
            new_owner = create_owner()
            adopted = kubectl_wait_object(
                "twingateresource",
                resource_name,
                lambda o: (
                    owners(o)
                    == [(expected_kind, owner_name, new_owner["metadata"]["uid"])]
                ),
                description="the recreated owner to adopt the child",
            )
            assert adopted["metadata"]["uid"] == tgr["metadata"]["uid"]
            assert adopted["spec"]["id"] == tgr["spec"]["id"]

            # It's the owner's child again, so removing the annotation deletes it.
            wait_handled_with_annotation(owner_kind, owner_name)
            remove_annotation(owner_kind, owner_name)
            kubectl_delete_wait(
                "twingateresource", resource_name, perform_deletion=False
            )
        finally:
            kubectl(f"delete {owner_kind} {owner_name} --ignore-not-found")

    assert runner.exception is None
    assert runner.exit_code == 0


def test_service_recreated_while_resource_terminating(run_kopf, random_name_generator):
    service_name = random_name_generator("test-own")
    resource_name = f"{service_name}-resource"

    with run_kopf(
        enable_connector_reconciler=False, enable_group_reconciler=False
    ) as runner:
        try:
            kubectl_create(service_manifest(service_name))
            old_tgr = kubectl_wait_object_handler_success(
                "twingateresource", resource_name, "twingate_resource_create"
            )
            old_id = old_tgr["spec"]["id"]

            # Hold the child in Terminating after the operator's own finalizer is done.
            kubectl_patch(
                f"twingateresource/{resource_name}",
                [
                    {
                        "op": "add",
                        "path": "/metadata/finalizers/-",
                        "value": HOLD_FINALIZER,
                    }
                ],
                "json",
            )
            kubectl(f"delete service {service_name} --wait=false")
            kubectl_wait_object(
                "twingateresource",
                resource_name,
                lambda o: (
                    bool(o["metadata"].get("deletionTimestamp"))
                    and o["metadata"].get("finalizers") == [HOLD_FINALIZER]
                ),
                description="the child to be terminating, held only by the test",
            )
            kubectl_delete_wait("service", service_name, perform_deletion=False)

            # The recreated Service waits for the dying child instead of updating it.
            kubectl_create(service_manifest(service_name))
            new_service = kubectl_get("service", service_name)
            wait_progress_message(
                "service", service_name, "twingate_service_create", "is being deleted"
            )

            release_hold(resource_name)

            def _recreated() -> dict | None:
                try:
                    tgr = kubectl_get("twingateresource", resource_name)
                except subprocess.CalledProcessError:
                    return None
                if tgr["metadata"].get("deletionTimestamp"):
                    return None
                if not tgr.get("spec", {}).get("id"):
                    return None
                return tgr

            new_tgr = poll_until(
                _recreated, timeout=180, description="a fresh child TwingateResource"
            )
            assert owners(new_tgr) == [
                ("Service", service_name, new_service["metadata"]["uid"])
            ]
            assert new_tgr["spec"]["id"] != old_id
        finally:
            # Never leave the test finalizer behind, or the object never goes away.
            # The object can change or vanish between the read and the patch.
            with contextlib.suppress(subprocess.CalledProcessError):
                release_hold(resource_name)
            kubectl(f"delete service {service_name} --ignore-not-found")

    assert runner.exception is None
    assert runner.exit_code == 0


def test_service_force_replaced_keeps_resource(run_kopf, random_name_generator):
    service_name = random_name_generator("test-own")
    resource_name = f"{service_name}-resource"

    with run_kopf(
        enable_connector_reconciler=False, enable_group_reconciler=False
    ) as runner:
        try:
            kubectl_create(service_manifest(service_name))
            old_service = kubectl_get("service", service_name)
            kubectl_wait_object_handler_success(
                "twingateresource", resource_name, "twingate_resource_create"
            )

            kubectl("replace --force -f -", input=service_manifest(service_name))
            new_uid = kubectl_get("service", service_name)["metadata"]["uid"]
            assert new_uid != old_service["metadata"]["uid"]

            # Either the operator takes the child over before GC deletes it, or GC
            # wins and the operator creates a new one. Both end up owned by the new
            # Service; GC must not remove it afterwards.
            def _owned_by_new_service() -> dict | None:
                try:
                    tgr = kubectl_get("twingateresource", resource_name)
                except subprocess.CalledProcessError:
                    return None
                if tgr["metadata"].get("deletionTimestamp"):
                    return None
                if owners(tgr) != [("Service", service_name, new_uid)]:
                    return None
                return tgr

            tgr = poll_until(
                _owned_by_new_service,
                timeout=180,
                description="the child to be owned by the new Service",
            )
            assert_unchanged_for("twingateresource", resource_name, tgr, seconds=15)
        finally:
            kubectl(f"delete service {service_name} --ignore-not-found")

    assert runner.exception is None
    assert runner.exit_code == 0
