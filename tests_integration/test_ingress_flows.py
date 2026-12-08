"""Integration tests for TwingateResources generated from annotated Ingresses.

Plan
----
An Ingress annotated ``resource.twingate.com: "true"`` gets a child TwingateResource
``<ingress>-ingress-resource``, owned by the Ingress, whose ``spec.address`` is the
Ingress's load balancer (``status.loadBalancer.ingress[0].hostname``, else ``.ip``)
or the ``resource.twingate.com/address`` annotation.

No ingress controller runs in the test cluster, so each test plays its part: it
writes ``status.loadBalancer`` through the status subresource
(``kubectl_patch(..., subresource="status")``). The Ingresses use an IngressClass
that does not exist, so a controller that does happen to run leaves them alone.

Kopf signals the tests wait on, instead of sleeping:

- ``twingate.com/twingate_ingress_create`` (progress annotation): holds the
  ``TemporaryError`` message while the handler retries for a missing address.
- ``twingate.com/last-handled-configuration`` (diffbase annotation): written once
  every handler of a cause has finished, successfully or with a permanent failure.
  It includes ``status.loadBalancer``, which the ``kopf.on.field`` handler adds to
  the diffed fields, so it also shows that a load balancer change was handled.

Cases:

- ``test_ingress_flows``: no LB status, so no child and a recorded retry; then an
  LB hostname creates the child (labels, pass-through annotations, ports 80+443,
  owner reference); an LB hostname change updates ``spec.address`` in place (same
  ``spec.id``) and in the Twingate backend; deleting the Ingress garbage-collects
  the child, which removes the backend Resource.
- ``test_ingress_flows_ip_fallback``: an LB status with only an ``ip`` uses the ip;
  adding a hostname to that entry switches the address to the hostname.
- ``test_ingress_flows_address_annotation``: the address annotation creates the
  child without any LB status, and still wins after an LB hostname appears.
- ``test_ingress_flows_annotation_disabled``: removing the ``resource.twingate.com``
  annotation, or setting it to ``"false"``, deletes the child but not the Ingress.
- ``test_ingress_flows_unsupported_type``: ``resource.twingate.com/type: WebApp``
  fails the handler permanently and creates no child.

``run_kopf`` cleans up the Twingate CRs; each test deletes its own Ingress.
"""

import subprocess
from collections.abc import Callable
from unittest.mock import ANY

import orjson as json
import pytest

from app.api import TwingateAPIClient
from app.settings import TwingateOperatorSettings
from tests_integration.utils import (
    WAIT_OBJECT_TIMEOUT,
    assert_log_message_contains,
    kubectl,
    kubectl_create,
    kubectl_delete_wait,
    kubectl_get,
    kubectl_patch,
    kubectl_wait_object,
    kubectl_wait_object_handler_success,
    load_stdout,
    poll_until,
)

ENABLED_ANNOTATION = "resource.twingate.com"
ADDRESS_ANNOTATION = "resource.twingate.com/address"
CREATE_PROGRESS_ANNOTATION = "twingate.com/twingate_ingress_create"
LAST_HANDLED_ANNOTATION = "twingate.com/last-handled-configuration"

# No IngressClass by this name exists, so no ingress controller writes the status.
NO_CONTROLLER_INGRESS_CLASS = "twingate-operator-integration-test"

INGRESS_PROTOCOLS = {
    "allowIcmp": False,
    "tcp": {
        "policy": "RESTRICTED",
        "ports": [{"end": 80, "start": 80}, {"end": 443, "start": 443}],
    },
    "udp": {"policy": "RESTRICTED", "ports": []},
}


def ingress_manifest(
    name: str,
    *,
    annotations: dict[str, str] | None = None,
    labels: dict[str, str] | None = None,
) -> str:
    obj = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "Ingress",
        "metadata": {
            "name": name,
            "labels": labels or {},
            "annotations": {ENABLED_ANNOTATION: "true", **(annotations or {})},
        },
        "spec": {
            "ingressClassName": NO_CONTROLLER_INGRESS_CLASS,
            "rules": [
                {
                    "host": "app.example.com",
                    "http": {
                        "paths": [
                            {
                                "path": "/",
                                "pathType": "Prefix",
                                "backend": {
                                    "service": {
                                        "name": name,
                                        "port": {"number": 80},
                                    }
                                },
                            }
                        ]
                    },
                }
            ],
        },
    }
    return json.dumps(obj).decode()


def set_load_balancer(ingress_name: str, *entries: dict[str, str]) -> None:
    """Write status.loadBalancer.ingress as an ingress controller would."""
    kubectl_patch(
        f"ingress/{ingress_name}",
        {"status": {"loadBalancer": {"ingress": list(entries)}}},
        subresource="status",
    )


def assert_not_found(resource_type: str, resource_name: str) -> None:
    with pytest.raises(subprocess.CalledProcessError) as exc_info:
        kubectl_get(resource_type, resource_name)
    assert b"(NotFound)" in (exc_info.value.stderr or b"")


def wait_ingress_handled(
    ingress_name: str,
    predicate: Callable[[dict], bool] = lambda _: True,
    *,
    description: str = "a handled configuration",
) -> dict:
    """Wait until Kopf has finished a cause whose stored essence matches ``predicate``."""

    def _handled(obj: dict) -> bool:
        annotations = obj["metadata"].get("annotations", {})
        if LAST_HANDLED_ANNOTATION not in annotations:
            return False
        return predicate(json.loads(annotations[LAST_HANDLED_ANNOTATION]))

    return kubectl_wait_object(
        "ingress", ingress_name, _handled, description=description
    )


def handled_load_balancer(essence: dict) -> dict:
    return essence.get("status", {}).get("loadBalancer") or {}


def wait_address(resource_name: str, address: str) -> dict:
    return kubectl_wait_object(
        "twingateresource",
        resource_name,
        lambda o: o.get("spec", {}).get("address") == address,
        description=f"spec.address {address!r}",
    )


def test_ingress_flows(run_kopf, random_name_generator):
    ingress_name = random_name_generator("test-ing")
    resource_name = f"{ingress_name}-ingress-resource"
    hostname = f"{ingress_name}.lb.example.com"
    new_hostname = f"{ingress_name}-v2.lb.example.com"
    INGRESS_OBJ = ingress_manifest(
        ingress_name,
        labels={"env": "dev", "team": "engineering"},
        annotations={
            "resource.twingate.com/name": "My Ingress",
            "resource.twingate.com/alias": "myingress.internal",
            "resource.twingate.com/isVisible": "true",
            "resource.twingate.com/isBrowserShortcutEnabled": "false",
        },
    )

    with run_kopf(
        enable_connector_reconciler=False, enable_group_reconciler=False
    ) as runner:
        try:
            kubectl_create(INGRESS_OBJ)
            ingress = kubectl_get("ingress", ingress_name)

            # (a) Without a load balancer address the handler records a retry and
            # creates nothing.
            kubectl_wait_object(
                "ingress",
                ingress_name,
                lambda o: (
                    "has no load balancer address yet"
                    in o["metadata"]
                    .get("annotations", {})
                    .get(CREATE_PROGRESS_ANNOTATION, "")
                ),
                description="a recorded retry for the missing load balancer address",
            )
            assert_not_found("twingateresource", resource_name)

            # Once the load balancer publishes a hostname, the retry creates the child.
            set_load_balancer(ingress_name, {"hostname": hostname})
            tgr = kubectl_wait_object_handler_success(
                "twingateresource", resource_name, "twingate_resource_create"
            )
            assert tgr["metadata"]["labels"] == {"env": "dev", "team": "engineering"}
            assert tgr["spec"] == {
                "address": hostname,
                "alias": "myingress.internal",
                "id": ANY,
                "isBrowserShortcutEnabled": False,
                "isVisible": True,
                "name": "My Ingress",
                "protocols": INGRESS_PROTOCOLS,
                "syncLabels": True,
                "type": "Network",
            }
            owner_refs = tgr["metadata"]["ownerReferences"]
            assert [(r["kind"], r["name"], r["uid"]) for r in owner_refs] == [
                ("Ingress", ingress_name, ingress["metadata"]["uid"])
            ]
            resource_id = tgr["spec"]["id"]

            client = TwingateAPIClient(TwingateOperatorSettings())
            backend = client.get_resource(resource_id)
            assert backend is not None
            assert backend.address.value == hostname

            # (b) A change to the load balancer status alone updates the address in
            # place, keeping the Twingate Resource it is bound to.
            set_load_balancer(ingress_name, {"hostname": new_hostname})
            tgr = wait_address(resource_name, new_hostname)
            assert tgr["spec"]["id"] == resource_id
            assert tgr["spec"]["protocols"] == INGRESS_PROTOCOLS

            def _backend_has_new_address() -> bool | None:
                resource = client.get_resource(resource_id)
                if resource is not None and resource.address.value == new_hostname:
                    return True
                return None

            poll_until(
                _backend_has_new_address,
                timeout=WAIT_OBJECT_TIMEOUT,
                description=f"backend Resource {resource_id} address {new_hostname!r}",
            )

            # (f) Deleting the Ingress garbage-collects the child, and the child's
            # delete handler removes the backend Resource.
            kubectl_delete_wait("ingress", ingress_name)
            kubectl_delete_wait(
                "twingateresource", resource_name, perform_deletion=False
            )
            assert client.get_resource(resource_id) is None
        finally:
            # run_kopf only cleans up twingate CRs, not the Ingress.
            kubectl(f"delete ingress {ingress_name} --ignore-not-found")

    assert runner.exception is None
    assert runner.exit_code == 0

    logs = load_stdout(runner.output)
    assert_log_message_contains(logs, "Handler 'twingate_ingress_create' succeeded.")


def test_ingress_flows_ip_fallback(run_kopf, random_name_generator):
    ingress_name = random_name_generator("test-ing")
    resource_name = f"{ingress_name}-ingress-resource"
    ip = "10.20.30.40"
    hostname = f"{ingress_name}.lb.example.com"

    with run_kopf(
        enable_connector_reconciler=False, enable_group_reconciler=False
    ) as runner:
        try:
            kubectl_create(ingress_manifest(ingress_name))
            # Kopf may see the Ingress before or after this patch; either way the
            # handler ends up reading the ip (at worst on its 30s retry).
            set_load_balancer(ingress_name, {"ip": ip})

            # (c) With no hostname, the ip is used.
            tgr = wait_address(resource_name, ip)
            assert tgr["spec"]["name"] == resource_name
            assert tgr["spec"]["protocols"] == INGRESS_PROTOCOLS
            resource_id = kubectl_wait_object_handler_success(
                "twingateresource", resource_name, "twingate_resource_create"
            )["spec"]["id"]

            # A hostname is preferred over the ip of the same entry.
            set_load_balancer(ingress_name, {"ip": ip, "hostname": hostname})
            tgr = wait_address(resource_name, hostname)
            assert tgr["spec"]["id"] == resource_id

            kubectl_delete_wait("ingress", ingress_name)
            kubectl_delete_wait(
                "twingateresource", resource_name, perform_deletion=False
            )
        finally:
            kubectl(f"delete ingress {ingress_name} --ignore-not-found")

    assert runner.exception is None
    assert runner.exit_code == 0


def test_ingress_flows_address_annotation(run_kopf, random_name_generator):
    ingress_name = random_name_generator("test-ing")
    resource_name = f"{ingress_name}-ingress-resource"
    address = f"{ingress_name}.internal.example.com"
    lb_hostname = f"{ingress_name}.lb.example.com"

    with run_kopf(
        enable_connector_reconciler=False, enable_group_reconciler=False
    ) as runner:
        try:
            # (d) The address annotation stands in for a load balancer that has not
            # published an address, so the child is created straight away.
            kubectl_create(
                ingress_manifest(
                    ingress_name, annotations={ADDRESS_ANNOTATION: address}
                )
            )
            tgr = kubectl_wait_object_handler_success(
                "twingateresource", resource_name, "twingate_resource_create"
            )
            assert tgr["spec"]["address"] == address
            assert tgr["spec"]["protocols"] == INGRESS_PROTOCOLS

            # Once the load balancer does publish a hostname, the annotation still
            # wins. Wait for Kopf to finish handling that change before checking.
            set_load_balancer(ingress_name, {"hostname": lb_hostname})
            wait_ingress_handled(
                ingress_name,
                lambda essence: (
                    handled_load_balancer(essence)
                    == {"ingress": [{"hostname": lb_hostname}]}
                ),
                description="the load balancer hostname change to be handled",
            )
            tgr = kubectl_get("twingateresource", resource_name)
            assert tgr["spec"]["address"] == address

            kubectl_delete_wait("ingress", ingress_name)
            kubectl_delete_wait(
                "twingateresource", resource_name, perform_deletion=False
            )
        finally:
            kubectl(f"delete ingress {ingress_name} --ignore-not-found")

    assert runner.exception is None
    assert runner.exit_code == 0


@pytest.mark.parametrize(
    "annotation_patch",
    [
        pytest.param(
            [{"op": "remove", "path": "/metadata/annotations/resource.twingate.com"}],
            id="removed",
        ),
        pytest.param(
            [
                {
                    "op": "replace",
                    "path": "/metadata/annotations/resource.twingate.com",
                    "value": "false",
                }
            ],
            id="changed-to-false",
        ),
    ],
)
def test_ingress_flows_annotation_disabled(
    run_kopf, random_name_generator, annotation_patch
):
    ingress_name = random_name_generator("test-ing")
    resource_name = f"{ingress_name}-ingress-resource"

    with run_kopf(
        enable_connector_reconciler=False, enable_group_reconciler=False
    ) as runner:
        try:
            # The address annotation skips the 30s wait for a load balancer.
            kubectl_create(
                ingress_manifest(
                    ingress_name,
                    annotations={ADDRESS_ANNOTATION: f"{ingress_name}.example.com"},
                )
            )
            kubectl_wait_object_handler_success(
                "twingateresource", resource_name, "twingate_resource_create"
            )

            # (e) Disabling the annotation deletes the child, not the Ingress.
            kubectl_patch(f"ingress/{ingress_name}", annotation_patch, "json")
            kubectl_delete_wait(
                "twingateresource", resource_name, perform_deletion=False
            )
            kubectl_get("ingress", ingress_name)

            kubectl_delete_wait("ingress", ingress_name)
        finally:
            kubectl(f"delete ingress {ingress_name} --ignore-not-found")

    assert runner.exception is None
    assert runner.exit_code == 0


def test_ingress_flows_unsupported_type(run_kopf, random_name_generator):
    ingress_name = random_name_generator("test-ing")
    resource_name = f"{ingress_name}-ingress-resource"

    with run_kopf(
        enable_connector_reconciler=False, enable_group_reconciler=False
    ) as runner:
        try:
            # An address is set so the only thing wrong is the type.
            kubectl_create(
                ingress_manifest(
                    ingress_name,
                    annotations={
                        ADDRESS_ANNOTATION: f"{ingress_name}.example.com",
                        "resource.twingate.com/type": "WebApp",
                    },
                )
            )

            # (g) The handler fails permanently. Kopf stores the handled
            # configuration once it gives up, and by then no child exists.
            wait_ingress_handled(
                ingress_name, description="the create to fail permanently"
            )
            assert_not_found("twingateresource", resource_name)

            kubectl_delete_wait("ingress", ingress_name)
        finally:
            kubectl(f"delete ingress {ingress_name} --ignore-not-found")

    assert runner.exception is None
    assert runner.exit_code == 0

    logs = load_stdout(runner.output)
    assert_log_message_contains(
        logs, "Unsupported resource type 'WebApp' for an Ingress"
    )
