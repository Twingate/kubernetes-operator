import datetime as dt
import logging
import re
from typing import Any, ClassVar, cast
from unittest.mock import MagicMock, patch

import kopf
import kubernetes
import pytest
import yaml
from kopf._cogs.configs import diffbase
from kopf._cogs.structs import diffs, patches, references
from kopf._core.intents import causes, registries
from kopf._core.intents.causes import Reason

from app.handlers.handlers_ingresses import (
    NO_ADDRESS_GRACE_PERIOD,
    NoLoadBalancerAddressError,
    ingress_load_balancer_address,
    ingress_to_twingate_resource,
    ingress_twingate_resource_name,
    twingate_ingress_annotation_removed,
    twingate_ingress_create,
)

EXPECTED_PROTOCOLS = {
    "allowIcmp": False,
    "tcp": {
        "policy": "RESTRICTED",
        "ports": [{"start": 80, "end": 80}, {"start": 443, "end": 443}],
    },
    "udp": {"policy": "RESTRICTED", "ports": []},
}


@pytest.fixture
def example_ingress_body():
    yaml_str = """
    apiVersion: networking.k8s.io/v1
    kind: Ingress
    metadata:
      name: my-ingress
      uid: my-ingress-uid
      labels:
        env: dev
      annotations:
        resource.twingate.com: "true"
    spec:
      ingressClassName: alb
      rules:
        - host: app.example.com
          http:
            paths:
              - path: /
                pathType: Prefix
                backend:
                  service:
                    name: my-service
                    port:
                      number: 80
    status:
      loadBalancer:
        ingress:
          - hostname: k8s-default-myingres-123.us-east-1.elb.amazonaws.com
    """
    return kopf.Body(yaml.safe_load(yaml_str))


def make_ingress_body(body: kopf.Body, *, annotations=None, status=None) -> kopf.Body:
    raw = {
        "apiVersion": body["apiVersion"],
        "kind": body["kind"],
        "metadata": {
            **body.metadata,
            "annotations": {**body.metadata.annotations, **(annotations or {})},
        },
        "spec": dict(body.spec),
        "status": dict(body.status) if status is None else status,
    }
    return kopf.Body(cast(kopf.RawBody, raw))


def owner_ref(body: kopf.Body) -> dict:
    return dict(kopf.build_owner_reference(body))


SERVICE_OWNER_REF = {
    "apiVersion": "v1",
    "kind": "Service",
    "name": "my-ingress",
    "uid": "service-uid",
    "controller": True,
    "blockOwnerDeletion": True,
}


@pytest.fixture
def k8s_customobjects_client_mock():
    client_mock = MagicMock()
    with patch("kubernetes.client.CustomObjectsApi") as k8sclient_mock:
        k8sclient_mock.return_value = client_mock
        yield client_mock


class TestIngressLoadBalancerAddress:
    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            ({"loadBalancer": {"ingress": [{"hostname": "lb.example"}]}}, "lb.example"),
            ({"loadBalancer": {"ingress": [{"ip": "10.0.0.1"}]}}, "10.0.0.1"),
            (
                {"loadBalancer": {"ingress": [{"hostname": "lb", "ip": "10.0.0.1"}]}},
                "lb",
            ),
            (
                {"loadBalancer": {"ingress": [{"ip": "10.0.0.1"}, {"ip": "10.0.0.2"}]}},
                "10.0.0.1",
            ),
            ({"loadBalancer": {"ingress": [{}]}}, None),
            ({"loadBalancer": {"ingress": []}}, None),
            ({"loadBalancer": {}}, None),
            ({}, None),
        ],
    )
    def test_address(self, example_ingress_body, status, expected):
        body = make_ingress_body(example_ingress_body, status=status)
        assert ingress_load_balancer_address(body) == expected


class TestIngressToTwingateResource:
    def test_default(self, example_ingress_body):
        assert ingress_to_twingate_resource(example_ingress_body, "default") == {
            "apiVersion": "twingate.com/v1beta",
            "kind": "TwingateResource",
            "metadata": {
                "name": "my-ingress-ingress-resource",
                "labels": {"env": "dev"},
            },
            "spec": {
                "name": "my-ingress-ingress-resource",
                "address": "k8s-default-myingres-123.us-east-1.elb.amazonaws.com",
                "protocols": EXPECTED_PROTOCOLS,
            },
        }

    def test_no_alias_default_from_rules_host(self, example_ingress_body):
        result = ingress_to_twingate_resource(example_ingress_body, "default")
        assert "alias" not in result["spec"]

    def test_extra_annotations(self, example_ingress_body):
        body = make_ingress_body(
            example_ingress_body,
            annotations={
                "resource.twingate.com/name": "My App",
                "resource.twingate.com/alias": "app.example.com",
                "resource.twingate.com/isVisible": "false",
                "resource.twingate.com/type": "Network",
            },
        )

        spec = ingress_to_twingate_resource(body, "default")["spec"]

        assert spec["name"] == "My App"
        assert spec["alias"] == "app.example.com"
        assert spec["isVisible"] is False
        assert spec["type"] == "Network"

    def test_address_annotation_is_ignored(self, example_ingress_body):
        # Editing an Ingress must not let anyone point the Resource elsewhere.
        body = make_ingress_body(
            example_ingress_body,
            annotations={"resource.twingate.com/address": "10.0.0.0/8"},
        )

        spec = ingress_to_twingate_resource(body, "default")["spec"]

        assert spec["address"] == (
            "k8s-default-myingres-123.us-east-1.elb.amazonaws.com"
        )

    def test_address_annotation_does_not_replace_load_balancer(
        self, example_ingress_body
    ):
        body = make_ingress_body(
            example_ingress_body,
            annotations={"resource.twingate.com/address": "custom.example.com"},
            status={},
        )

        with pytest.raises(kopf.TemporaryError, match="no load balancer address"):
            ingress_to_twingate_resource(body, "default")

    def test_load_balancer_not_ready_raises_temporary_error(self, example_ingress_body):
        body = make_ingress_body(example_ingress_body, status={})

        with pytest.raises(kopf.TemporaryError, match="no load balancer address"):
            ingress_to_twingate_resource(body, "default")

    @pytest.mark.parametrize("resource_type", ["WebApp", "Kubernetes", "Bogus"])
    def test_unsupported_resource_type(self, example_ingress_body, resource_type):
        body = make_ingress_body(
            example_ingress_body,
            annotations={"resource.twingate.com/type": resource_type},
        )

        with pytest.raises(kopf.PermanentError, match="Unsupported resource type"):
            ingress_to_twingate_resource(body, "default")

    def test_unsupported_resource_type_fails_without_load_balancer(
        self, example_ingress_body
    ):
        body = make_ingress_body(
            example_ingress_body,
            annotations={"resource.twingate.com/type": "WebApp"},
            status={},
        )

        with pytest.raises(kopf.PermanentError, match="Unsupported resource type"):
            ingress_to_twingate_resource(body, "default")

    def test_empty_resource_type_means_network(self, example_ingress_body):
        body = make_ingress_body(
            example_ingress_body, annotations={"resource.twingate.com/type": ""}
        )

        spec = ingress_to_twingate_resource(body, "default")["spec"]

        assert "type" not in spec


class TestTwingateIngressCreate:
    def call(self, body, reason=Reason.CREATE):
        twingate_ingress_create(
            body, body.spec, "default", body.metadata, MagicMock(), reason
        )

    def test_creates_twingate_resource(
        self,
        example_ingress_body,
        kopf_info_mock,
        kopf_adopt_mock,
        k8s_customobjects_client_mock,
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = None

        self.call(example_ingress_body)

        expected = ingress_to_twingate_resource(example_ingress_body, "default")
        kopf_adopt_mock.assert_called_once_with(expected)
        k8s_customobjects_client_mock.create_namespaced_custom_object.assert_called_once_with(
            "twingate.com", "v1beta", "default", "twingateresources", expected
        )
        k8s_customobjects_client_mock.replace_namespaced_custom_object.assert_not_called()

    def test_load_balancer_change_updates_child_address(
        self,
        example_ingress_body,
        kopf_info_mock,
        kopf_adopt_mock,
        k8s_customobjects_client_mock,
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = {
            "metadata": {
                "name": "my-ingress-ingress-resource",
                "labels": {},
                "ownerReferences": [owner_ref(example_ingress_body)],
            },
            "spec": {
                "id": "1",
                "name": "my-ingress-ingress-resource",
                "address": "old-lb.example.com",
                "protocols": EXPECTED_PROTOCOLS,
            },
        }

        self.call(example_ingress_body, Reason.UPDATE)

        k8s_customobjects_client_mock.replace_namespaced_custom_object.assert_called_once_with(
            "twingate.com",
            "v1beta",
            "default",
            "twingateresources",
            "my-ingress-ingress-resource",
            {
                "metadata": {
                    "name": "my-ingress-ingress-resource",
                    "labels": {"env": "dev"},
                    "ownerReferences": [owner_ref(example_ingress_body)],
                },
                "spec": {
                    "id": "1",
                    "name": "my-ingress-ingress-resource",
                    "address": "k8s-default-myingres-123.us-east-1.elb.amazonaws.com",
                    "protocols": EXPECTED_PROTOCOLS,
                },
            },
        )
        k8s_customobjects_client_mock.create_namespaced_custom_object.assert_not_called()

    def test_replace_without_id_when_child_not_synced_yet(
        self,
        example_ingress_body,
        kopf_info_mock,
        kopf_adopt_mock,
        k8s_customobjects_client_mock,
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = {
            "metadata": {
                "name": "my-ingress-ingress-resource",
                "labels": {},
                "ownerReferences": [owner_ref(example_ingress_body)],
            },
            "spec": {"name": "my-ingress-ingress-resource", "address": "old"},
        }

        self.call(example_ingress_body, Reason.UPDATE)

        replaced = (
            k8s_customobjects_client_mock.replace_namespaced_custom_object.call_args[0][
                5
            ]
        )
        assert "id" not in replaced["spec"]

    def test_load_balancer_not_ready_does_not_touch_k8s(
        self,
        example_ingress_body,
        kopf_info_mock,
        kopf_adopt_mock,
        k8s_customobjects_client_mock,
    ):
        body = make_ingress_body(example_ingress_body, status={})

        with pytest.raises(kopf.TemporaryError):
            self.call(body)

        k8s_customobjects_client_mock.create_namespaced_custom_object.assert_not_called()
        k8s_customobjects_client_mock.replace_namespaced_custom_object.assert_not_called()


class TestIngressLosesLoadBalancerAddress:
    """An Ingress whose address goes away loses its child after a grace period."""

    def call(self, body, runtime):
        twingate_ingress_create(
            body,
            body.spec,
            "default",
            body.metadata,
            MagicMock(),
            Reason.UPDATE,
            runtime=runtime,
        )

    def child(self, refs, **metadata):
        return {
            "metadata": {
                "name": "my-ingress-ingress-resource",
                "uid": "tr-uid",
                "ownerReferences": refs,
                **metadata,
            },
            "spec": {
                "id": "1",
                "name": "my-ingress-ingress-resource",
                "address": "34.1.2.3",
            },
        }

    @pytest.fixture
    def no_address_body(self, example_ingress_body):
        return make_ingress_body(example_ingress_body, status={})

    def test_keeps_child_during_grace_period(
        self, no_address_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            self.child([owner_ref(no_address_body)])
        )

        with pytest.raises(NoLoadBalancerAddressError) as exc_info:
            self.call(
                no_address_body, NO_ADDRESS_GRACE_PERIOD - dt.timedelta(seconds=1)
            )

        assert exc_info.value.delay == 30
        k8s_customobjects_client_mock.get_namespaced_custom_object.assert_not_called()
        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_not_called()
        kopf_info_mock.assert_not_called()

    @pytest.mark.parametrize("stale", [False, True], ids=["owned", "stale"])
    def test_deletes_child_after_grace_period(
        self, no_address_body, kopf_info_mock, k8s_customobjects_client_mock, stale
    ):
        ref = owner_ref(no_address_body)
        if stale:
            ref["uid"] = "previous-uid"
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            self.child([ref])
        )

        with pytest.raises(NoLoadBalancerAddressError):
            self.call(no_address_body, NO_ADDRESS_GRACE_PERIOD)

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_called_once_with(
            "twingate.com",
            "v1beta",
            "default",
            "twingateresources",
            "my-ingress-ingress-resource",
            body=kubernetes.client.V1DeleteOptions(
                preconditions=kubernetes.client.V1Preconditions(uid="tr-uid")
            ),
        )
        kopf_info_mock.assert_called_once()
        assert kopf_info_mock.call_args.kwargs["message"].startswith(
            "Deleted TwingateResource my-ingress-ingress-resource: Ingress has had "
            "no load balancer address"
        )
        k8s_customobjects_client_mock.create_namespaced_custom_object.assert_not_called()
        k8s_customobjects_client_mock.replace_namespaced_custom_object.assert_not_called()

    @pytest.mark.parametrize(
        "refs",
        [
            pytest.param(
                [{**SERVICE_OWNER_REF, "name": "my-ingress-ingress"}],
                id="service-owned",
            ),
            pytest.param([], id="unowned"),
        ],
    )
    def test_keeps_child_it_does_not_own(
        self, no_address_body, kopf_info_mock, k8s_customobjects_client_mock, refs
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            self.child(refs)
        )

        with pytest.raises(NoLoadBalancerAddressError):
            self.call(no_address_body, NO_ADDRESS_GRACE_PERIOD)

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_not_called()
        kopf_info_mock.assert_not_called()

    def test_skips_child_already_being_deleted(
        self, no_address_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            self.child(
                [owner_ref(no_address_body)],
                deletionTimestamp="2026-12-07T00:00:00Z",
            )
        )

        with pytest.raises(NoLoadBalancerAddressError):
            self.call(no_address_body, NO_ADDRESS_GRACE_PERIOD)

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_not_called()
        kopf_info_mock.assert_not_called()

    def test_no_child(
        self, no_address_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = None

        with pytest.raises(NoLoadBalancerAddressError):
            self.call(no_address_body, NO_ADDRESS_GRACE_PERIOD)

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_not_called()
        kopf_info_mock.assert_not_called()


class TestTwingateIngressAnnotationRemoved:
    def call(self, body):
        twingate_ingress_annotation_removed(
            body, body.spec, "default", body.metadata, MagicMock()
        )

    def test_deletes_twingate_resource_when_it_exists(
        self, example_ingress_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = {
            "metadata": {
                "name": "my-ingress-ingress-resource",
                "uid": "tr-uid",
                "ownerReferences": [owner_ref(example_ingress_body)],
            },
            "spec": {"id": "1", "name": "my-ingress-ingress-resource"},
        }

        self.call(example_ingress_body)

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_called_once_with(
            "twingate.com",
            "v1beta",
            "default",
            "twingateresources",
            "my-ingress-ingress-resource",
            body=kubernetes.client.V1DeleteOptions(
                preconditions=kubernetes.client.V1Preconditions(uid="tr-uid")
            ),
        )

    def test_does_not_delete_when_twingate_resource_does_not_exist(
        self, example_ingress_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = None

        self.call(example_ingress_body)

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_not_called()


class TestIngressOwnership:
    def create(self, body):
        twingate_ingress_create(
            body, body.spec, "default", body.metadata, MagicMock(), Reason.UPDATE
        )

    def remove(self, body):
        twingate_ingress_annotation_removed(
            body, body.spec, "default", body.metadata, MagicMock()
        )

    def existing(self, refs):
        metadata: dict = {"name": "my-ingress-ingress-resource", "labels": {}}
        if refs is not None:
            metadata["ownerReferences"] = refs
        return {
            "metadata": metadata,
            "spec": {"id": "1", "name": "my-ingress-ingress-resource"},
        }

    @pytest.mark.parametrize(
        "refs",
        [
            # Service "my-ingress" collides: it generates "my-ingress-resource",
            # but a Service named "my-ingress-ingress" would generate this name.
            pytest.param(
                [{**SERVICE_OWNER_REF, "name": "my-ingress-ingress"}],
                id="service-owned",
            ),
            pytest.param(None, id="unowned"),
        ],
    )
    def test_create_refuses_resource_it_does_not_own(
        self,
        example_ingress_body,
        kopf_info_mock,
        kopf_adopt_mock,
        k8s_customobjects_client_mock,
        refs,
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            self.existing(refs)
        )

        with pytest.raises(kopf.TemporaryError, match="is not owned by Ingress"):
            self.create(example_ingress_body)

        k8s_customobjects_client_mock.replace_namespaced_custom_object.assert_not_called()
        k8s_customobjects_client_mock.create_namespaced_custom_object.assert_not_called()

    def test_create_adopts_resource_from_previous_ingress(
        self,
        example_ingress_body,
        kopf_info_mock,
        kopf_adopt_mock,
        k8s_customobjects_client_mock,
    ):
        stale = {**owner_ref(example_ingress_body), "uid": "previous-uid"}
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            self.existing([stale])
        )

        self.create(example_ingress_body)

        replaced = (
            k8s_customobjects_client_mock.replace_namespaced_custom_object.call_args[0][
                5
            ]
        )
        assert replaced["metadata"]["ownerReferences"] == [
            owner_ref(example_ingress_body)
        ]
        assert replaced["metadata"]["ownerReferences"][0]["apiVersion"] == (
            "networking.k8s.io/v1"
        )
        assert replaced["spec"]["id"] == "1"

    def test_create_waits_for_terminating_resource(
        self,
        example_ingress_body,
        kopf_info_mock,
        kopf_adopt_mock,
        k8s_customobjects_client_mock,
    ):
        existing = self.existing([owner_ref(example_ingress_body)])
        existing["metadata"]["deletionTimestamp"] = "2026-12-07T00:00:00Z"
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            existing
        )

        with pytest.raises(kopf.TemporaryError, match="is being deleted"):
            self.create(example_ingress_body)

        k8s_customobjects_client_mock.replace_namespaced_custom_object.assert_not_called()

    def test_create_passes_retry_through(
        self,
        example_ingress_body,
        kopf_info_mock,
        kopf_adopt_mock,
        k8s_customobjects_client_mock,
    ):
        existing = self.existing([owner_ref(example_ingress_body)])
        existing["metadata"]["deletionTimestamp"] = "2026-12-07T00:00:00Z"
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            existing
        )

        with pytest.raises(kopf.TemporaryError) as exc_info:
            twingate_ingress_create(
                example_ingress_body,
                example_ingress_body.spec,
                "default",
                example_ingress_body.metadata,
                MagicMock(),
                Reason.UPDATE,
                retry=3,
            )

        assert exc_info.value.delay == 40

    @pytest.mark.parametrize(
        "refs",
        [
            pytest.param(
                [{**SERVICE_OWNER_REF, "name": "my-ingress-ingress"}],
                id="service-owned",
            ),
            pytest.param(None, id="unowned"),
        ],
    )
    def test_annotation_removed_does_not_delete_resource_it_does_not_own(
        self, example_ingress_body, kopf_info_mock, k8s_customobjects_client_mock, refs
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            self.existing(refs)
        )

        self.remove(example_ingress_body)

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_not_called()


REMOVED_HANDLER_ID = (
    "twingate_ingress_annotation_removed/metadata.annotations.resource.twingate.com"
)


class TestIngressHandlerRouting:
    """Which handlers Kopf selects for Ingress changes, using the real registry."""

    RESOURCE = references.Resource(
        group="networking.k8s.io",
        version="v1",
        plural="ingresses",
        namespaced=True,
        subresources=frozenset({"status"}),
    )
    ENABLED: ClassVar[dict[str, str]] = {"resource.twingate.com": "true"}

    def body(self, annotations, load_balancer=None) -> kopf.Body:
        raw: dict = {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "Ingress",
            "metadata": {
                "name": "x",
                "namespace": "default",
                "annotations": annotations,
            },
            "spec": {"rules": []},
        }
        if load_balancer is not None:
            raw["status"] = {"loadBalancer": load_balancer}
        return kopf.Body(cast(kopf.RawBody, raw))

    def handler_ids(self, reason, old_body, new_body) -> list[str]:
        # Kopf has no public API for "which handlers would run for this change".
        changing = registries.get_default_registry()._changing  # noqa: SLF001
        extra = changing.get_extra_fields(resource=self.RESOURCE)
        storage = diffbase.AnnotationsDiffBaseStorage(prefix="twingate.com")
        old = storage.build(body=old_body, extra_fields=extra) if old_body else None
        new = storage.build(body=new_body, extra_fields=extra)
        cause = causes.ChangingCause(
            logger=logging.getLogger(),
            indices=cast(Any, {}),
            memo=cast(Any, None),
            resource=self.RESOURCE,
            patch=patches.Patch(),
            body=new_body,
            initial=False,
            reason=reason,
            diff=diffs.diff(old, new),
            old=old,
            new=new,
        )
        return [h.id for h in changing.get_handlers(cause=cause)]

    def test_load_balancer_change_reconciles_once(self):
        old = self.body(self.ENABLED, {"ingress": [{"hostname": "a"}]})
        new = self.body(self.ENABLED, {"ingress": [{"hostname": "b"}]})

        assert self.handler_ids(Reason.UPDATE, old, new) == ["twingate_ingress_create"]

    def test_load_balancer_assigned_reconciles_once(self):
        old = self.body(self.ENABLED)
        new = self.body(self.ENABLED, {"ingress": [{"hostname": "b"}]})

        assert self.handler_ids(Reason.UPDATE, old, new) == ["twingate_ingress_create"]

    def test_create_reconciles_once(self):
        new = self.body(self.ENABLED, {"ingress": [{"hostname": "a"}]})

        assert self.handler_ids(Reason.CREATE, None, new) == ["twingate_ingress_create"]

    def test_unannotated_ingress_is_ignored(self):
        old = self.body({}, {"ingress": [{"hostname": "a"}]})
        new = self.body({}, {"ingress": [{"hostname": "b"}]})

        assert self.handler_ids(Reason.UPDATE, old, new) == []

    def test_annotation_removed_routes_to_delete(self):
        lb = {"ingress": [{"hostname": "a"}]}
        old = self.body(self.ENABLED, lb)
        new = self.body({}, lb)

        assert self.handler_ids(Reason.UPDATE, old, new) == [REMOVED_HANDLER_ID]


DNS_SUBDOMAIN = re.compile(
    r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$"
)


class TestIngressTwingateResourceName:
    def test_short_name_unchanged(self):
        assert ingress_twingate_resource_name("web") == "web-ingress-resource"

    def test_longest_name_that_fits_unchanged(self):
        name = "a" * (253 - len("-ingress-resource"))

        assert ingress_twingate_resource_name(name) == f"{name}-ingress-resource"

    @pytest.mark.parametrize(
        "ingress_name",
        [
            pytest.param("a" * 237, id="one-over"),
            pytest.param("a" * 253, id="max-length"),
            pytest.param("a" * 224 + "." + "b" * 28, id="dot-at-cut"),
            pytest.param("a" * 224 + "-" + "b" * 28, id="dash-at-cut"),
        ],
    )
    def test_long_name_is_valid_and_bounded(self, ingress_name):
        name = ingress_twingate_resource_name(ingress_name)

        assert len(name) <= 253
        assert name.endswith("-ingress-resource")
        assert DNS_SUBDOMAIN.match(name)
        assert ingress_twingate_resource_name(ingress_name) == name

    def test_long_names_sharing_a_prefix_differ(self):
        prefix = "a" * 240

        assert ingress_twingate_resource_name(
            prefix + "x"
        ) != ingress_twingate_resource_name(prefix + "y")

    def test_child_uses_truncated_name(self, example_ingress_body):
        long_name = "a" * 250
        raw = {
            **example_ingress_body,
            "metadata": {**example_ingress_body.metadata, "name": long_name},
        }
        child = ingress_to_twingate_resource(
            kopf.Body(cast(kopf.RawBody, raw)), "default"
        )

        expected = ingress_twingate_resource_name(long_name)
        assert child["metadata"]["name"] == expected
        assert child["spec"]["name"] == expected
