from unittest.mock import ANY, MagicMock, patch

import kopf
import kubernetes
import pytest
import yaml
from kopf._core.intents.causes import Reason

from app.crds import ResourceType
from app.handlers.handlers_services import (
    ALLOWED_EXTRA_ANNOTATIONS,
    GENERATED_FROM_ANNOTATION,
    ChildOwnership,
    classify_child_ownership,
    create_or_replace_twingate_resource,
    k8s_get_twingate_resource,
    merge_owner_references,
    owner_identity,
    service_to_twingate_resource,
    twingate_service_annotation_removed,
    twingate_service_create,
)

# Ignore the fact we use _cogs here


@pytest.fixture
def example_service_body():
    yaml_str = """
    apiVersion: v1
    kind: Service
    metadata:
      name: my-service
      uid: my-service-uid
      labels:
        env: dev
      annotations:
        resource.twingate.com: "true"
        resource.twingate.com/alias: "myapp.internal"
    spec:
      type: ClusterIP
      selector:
        app.kubernetes.io/name: MyApp
      ports:
        - name: http
          protocol: TCP
          port: 80
          targetPort: 9376
        - name: https
          protocol: TCP
          port: 443
          targetPort: 9377
        - protocol: UDP
          port: 22
          targetPort: 9376
          name: ssh
    """
    return kopf.Body(yaml.safe_load(yaml_str))


@pytest.fixture
def example_webapp_service_body():
    yaml_str = """
    apiVersion: v1
    kind: Service
    metadata:
      name: web-app
      uid: web-app-uid
      labels:
        env: dev
      annotations:
        resource.twingate.com: "true"
        resource.twingate.com/type: "WebApp"
        resource.twingate.com/gatewayName: "example-gateway"
        resource.twingate.com/downstreamPort: "80"
        resource.twingate.com/upstreamPort: "8080"
        resource.twingate.com/alias: "alias.int"
    spec:
      selector:
        app.kubernetes.io/name: web-app
      type: ClusterIP
      ports:
        - name: http
          protocol: TCP
          port: 8080
          targetPort: http
    """
    return kopf.Body(yaml.safe_load(yaml_str))


def owner_ref(body: kopf.Body) -> dict:
    return dict(kopf.build_owner_reference(body))


def delete_options(uid: str) -> kubernetes.client.V1DeleteOptions:
    return kubernetes.client.V1DeleteOptions(
        preconditions=kubernetes.client.V1Preconditions(uid=uid)
    )


def api_exception(status: int) -> kubernetes.client.exceptions.ApiException:
    return kubernetes.client.exceptions.ApiException(status=status)


@pytest.fixture
def k8s_customobjects_client_mock():
    client_mock = MagicMock()
    with patch("kubernetes.client.CustomObjectsApi") as k8sclient_mock:
        k8sclient_mock.return_value = client_mock
        yield client_mock


class TestServiceToTwingateResource:
    @pytest.mark.parametrize(
        "annotation_name_converter", [None, *ALLOWED_EXTRA_ANNOTATIONS]
    )
    def test_with_extra_annotation(
        self, example_service_body, annotation_name_converter
    ):
        expected = {
            "apiVersion": "twingate.com/v1beta",
            "kind": "TwingateResource",
            "metadata": {"name": "my-service-resource", "labels": {"env": "dev"}},
            "spec": {
                "name": "my-service-resource",
                "address": "my-service.default.svc.cluster.local",
                "alias": "myapp.internal",
                "protocols": {
                    "allowIcmp": False,
                    "tcp": {
                        "policy": "RESTRICTED",
                        "ports": [{"start": 80, "end": 80}, {"start": 443, "end": 443}],
                    },
                    "udp": {
                        "policy": "RESTRICTED",
                        "ports": [{"start": 22, "end": 22}],
                    },
                },
            },
        }

        expected_annotation_values = {
            "name": "my resource",
            "alias": "myapp.internal",
            "isBrowserShortcutEnabled": True,
            "securityPolicyId": "12345",
            "isVisible": True,
            "syncLabels": True,
            "type": ResourceType.NETWORK,
        }

        if annotation_name_converter is not None:
            name, _ = annotation_name_converter
            example_service_body.metadata["annotations"][
                f"resource.twingate.com/{name}"
            ] = str(expected_annotation_values[name])

            expected["spec"][name] = expected_annotation_values[name]

        result = service_to_twingate_resource(example_service_body, "default")
        assert result == expected

    def test_webapp_resource_type_annotation(self, example_webapp_service_body):
        namespace = "custom-namespace"

        result = service_to_twingate_resource(example_webapp_service_body, namespace)

        assert result["spec"] == {
            "name": "web-app-resource",
            "address": "web-app.custom-namespace.svc.cluster.local",
            "alias": "alias.int",
            "type": ResourceType.WEB_APP,
            "gatewayRef": {
                "name": "example-gateway",
                "namespace": namespace,
            },
            "downstream": {"port": 80},
            "upstream": {"port": 8080},
        }

    def test_webapp_resource_type_annotation_with_explicit_gateway_namespace(
        self, example_webapp_service_body
    ):
        example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/gatewayNamespace"
        ] = "gateway-namespace"

        result = service_to_twingate_resource(
            example_webapp_service_body, "custom-namespace"
        )

        assert result["spec"]["gatewayRef"] == {
            "name": "example-gateway",
            "namespace": "gateway-namespace",
        }

    @pytest.mark.parametrize("resource_type", ["Bogus", "Kubernetes"])
    def test_unsupported_resource_type_annotation(
        self, example_service_body, resource_type
    ):
        example_service_body.metadata["annotations"]["resource.twingate.com/type"] = (
            resource_type
        )

        with pytest.raises(
            kopf.PermanentError,
            match=rf"Unsupported resource type '{resource_type}'",
        ):
            service_to_twingate_resource(example_service_body, "default")

    def test_webapp_resource_type_annotation_without_gateway_name(
        self, example_webapp_service_body
    ):
        del example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/gatewayName"
        ]

        with pytest.raises(
            kopf.PermanentError,
            match=r"resource.twingate.com/gatewayName annotation is required",
        ):
            service_to_twingate_resource(example_webapp_service_body, "default")

    def test_webapp_resource_downstream_port_defaults_to_single_service_port(
        self, example_webapp_service_body
    ):
        del example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/downstreamPort"
        ]

        result = service_to_twingate_resource(example_webapp_service_body, "default")

        # The fixture Service exposes a single TCP port (8080).
        assert result["spec"]["downstream"] == {"port": 8080}

    def test_webapp_resource_downstream_port_required_when_multiple_service_ports(
        self, example_webapp_service_body
    ):
        del example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/downstreamPort"
        ]
        example_webapp_service_body.spec["ports"].append(
            {"name": "https", "protocol": "TCP", "port": 9090, "targetPort": "https"}
        )

        with pytest.raises(
            kopf.PermanentError,
            match=r"resource.twingate.com/downstreamPort annotation is required",
        ):
            service_to_twingate_resource(example_webapp_service_body, "default")

    def test_webapp_resource_explicit_downstream_port_need_not_match_service_port(
        self, example_webapp_service_body
    ):
        # downstream is client-facing and arbitrary; it need not be a Service port.
        example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/downstreamPort"
        ] = "12345"

        result = service_to_twingate_resource(example_webapp_service_body, "default")

        assert result["spec"]["downstream"] == {"port": 12345}

    def test_webapp_resource_upstream_port_defaults_to_single_service_port(
        self, example_webapp_service_body
    ):
        del example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/upstreamPort"
        ]

        result = service_to_twingate_resource(example_webapp_service_body, "default")

        # The fixture Service exposes a single TCP port (8080).
        assert result["spec"]["upstream"] == {"port": 8080}

    def test_webapp_resource_upstream_port_required_when_multiple_service_ports(
        self, example_webapp_service_body
    ):
        del example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/upstreamPort"
        ]
        example_webapp_service_body.spec["ports"].append(
            {"name": "https", "protocol": "TCP", "port": 9090, "targetPort": "https"}
        )

        with pytest.raises(
            kopf.PermanentError,
            match=r"resource.twingate.com/upstreamPort annotation is required",
        ):
            service_to_twingate_resource(example_webapp_service_body, "default")

    def test_webapp_resource_explicit_upstream_port_selects_among_service_ports(
        self, example_webapp_service_body
    ):
        example_webapp_service_body.spec["ports"].append(
            {"name": "https", "protocol": "TCP", "port": 9090, "targetPort": "https"}
        )
        example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/upstreamPort"
        ] = "9090"

        result = service_to_twingate_resource(example_webapp_service_body, "default")

        assert result["spec"]["upstream"] == {"port": 9090}

    def test_webapp_resource_explicit_upstream_port_not_exposed_by_service(
        self, example_webapp_service_body
    ):
        example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/upstreamPort"
        ] = "9999"

        with pytest.raises(
            kopf.PermanentError,
            match=r"resource.twingate.com/upstreamPort annotation \(9999\) must match "
            r"a TCP port exposed by the Service",
        ):
            service_to_twingate_resource(example_webapp_service_body, "default")

    def test_webapp_resource_non_integer_downstream_port(
        self, example_webapp_service_body
    ):
        example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/downstreamPort"
        ] = "not-a-number"

        with pytest.raises(
            kopf.PermanentError,
            match=r"resource.twingate.com/downstreamPort annotation must be an integer",
        ):
            service_to_twingate_resource(example_webapp_service_body, "default")

    def test_webapp_resource_non_integer_upstream_port(
        self, example_webapp_service_body
    ):
        example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/upstreamPort"
        ] = "not-a-number"

        with pytest.raises(
            kopf.PermanentError,
            match=r"resource.twingate.com/upstreamPort annotation must be an integer",
        ):
            service_to_twingate_resource(example_webapp_service_body, "default")

    def test_webapp_resource_tls_mode_annotations(self, example_webapp_service_body):
        example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/downstreamTLSMode"
        ] = "TLS13"
        example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/upstreamTLSMode"
        ] = "VERIFY_FULL"

        result = service_to_twingate_resource(example_webapp_service_body, "default")

        assert result["spec"]["downstream"] == {"port": 80, "tlsMode": "TLS13"}
        assert result["spec"]["upstream"] == {"port": 8080, "tlsMode": "VERIFY_FULL"}

    def test_webapp_resource_without_tls_mode_annotations(
        self, example_webapp_service_body
    ):
        result = service_to_twingate_resource(example_webapp_service_body, "default")

        assert result["spec"]["downstream"] == {"port": 80}
        assert result["spec"]["upstream"] == {"port": 8080}

    def test_webapp_resource_invalid_downstream_tls_mode(
        self, example_webapp_service_body
    ):
        example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/downstreamTLSMode"
        ] = "VERIFY_FULL"

        with pytest.raises(
            kopf.PermanentError,
            match=r"resource.twingate.com/downstreamTLSMode annotation must be one of "
            r"\['TLS13', 'NONE'\]",
        ):
            service_to_twingate_resource(example_webapp_service_body, "default")

    def test_webapp_resource_invalid_upstream_tls_mode(
        self, example_webapp_service_body
    ):
        example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/upstreamTLSMode"
        ] = "TLS13"

        with pytest.raises(
            kopf.PermanentError,
            match=r"resource.twingate.com/upstreamTLSMode annotation must be one of "
            r"\['VERIFY_FULL', 'VERIFY_CA', 'INSECURE', 'NONE'\]",
        ):
            service_to_twingate_resource(example_webapp_service_body, "default")

    def test_webapp_resource_request_header_rewrites(self, example_webapp_service_body):
        example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/requestHeaderRewrites"
        ] = '{"Host": "example.com", "X-Foo": "bar"}'

        result = service_to_twingate_resource(example_webapp_service_body, "default")

        assert result["spec"]["requestHeaderRewrites"] == [
            {"name": "Host", "value": "example.com"},
            {"name": "X-Foo", "value": "bar"},
        ]

    def test_webapp_resource_without_request_header_rewrites(
        self, example_webapp_service_body
    ):
        result = service_to_twingate_resource(example_webapp_service_body, "default")

        assert "requestHeaderRewrites" not in result["spec"]

    def test_webapp_resource_invalid_request_header_rewrites(
        self, example_webapp_service_body
    ):
        example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/requestHeaderRewrites"
        ] = "not-json"

        with pytest.raises(
            kopf.PermanentError,
            match=r"resource.twingate.com/requestHeaderRewrites annotation must be a JSON",
        ):
            service_to_twingate_resource(example_webapp_service_body, "default")

    def test_webapp_resource_non_object_request_header_rewrites(
        self, example_webapp_service_body
    ):
        example_webapp_service_body.metadata["annotations"][
            "resource.twingate.com/requestHeaderRewrites"
        ] = '[{"key": "Host", "value": "example.com"}]'

        with pytest.raises(
            kopf.PermanentError,
            match=r"resource.twingate.com/requestHeaderRewrites annotation must be a JSON",
        ):
            service_to_twingate_resource(example_webapp_service_body, "default")


class TestK8sGetTwingateResource:
    def test_handles_404_returns_none(self, k8s_customobjects_client_mock):
        k8s_customobjects_client_mock.get_namespaced_custom_object.side_effect = (
            kubernetes.client.exceptions.ApiException(status=404)
        )
        assert k8s_get_twingate_resource("default", "test") is None

    def test_reraises_non_404_exceptions(self, k8s_customobjects_client_mock):
        k8s_customobjects_client_mock.get_namespaced_custom_object.side_effect = (
            kubernetes.client.exceptions.ApiException(status=500)
        )
        with pytest.raises(kubernetes.client.exceptions.ApiException):
            k8s_get_twingate_resource("default", "test")


class TestTwingateServiceCreate:
    def test_create_service_triggers_creation_of_twingate_resource(
        self, example_service_body, kopf_handler_runner, k8s_customobjects_client_mock
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = None

        twingate_service_create(
            example_service_body,
            example_service_body.spec,
            "default",
            example_service_body.metadata,
            MagicMock(),
            Reason.CREATE,
        )

        expected = service_to_twingate_resource(example_service_body, "default")
        expected["metadata"]["annotations"] = {
            GENERATED_FROM_ANNOTATION: "Service/my-service"
        }
        k8s_customobjects_client_mock.patch_namespaced_custom_object.assert_not_called()
        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_not_called()
        k8s_customobjects_client_mock.create_namespaced_custom_object.assert_called_once_with(
            "twingate.com", "v1beta", "default", "twingateresources", expected
        )

    def test_update_service_propogates_changes_to_twingate_resource(
        self, example_service_body, kopf_handler_runner, k8s_customobjects_client_mock
    ):
        existing_resource = {
            "metadata": {
                "name": "my-service-resource",
                "labels": {},
                "ownerReferences": [owner_ref(example_service_body)],
            },
            "spec": {
                "id": "1",
                "name": "my-service-resource",
                "address": "my-service.default.svc.cluster.local",
                "protocols": {
                    "allowIcmp": False,
                    "tcp": {
                        "policy": "RESTRICTED",
                        "ports": [{"start": 80, "end": 80}, {"start": 443, "end": 443}],
                    },
                    "udp": {
                        "policy": "RESTRICTED",
                        "ports": [{"start": 22, "end": 22}],
                    },
                },
            },
        }
        updated_resource = {
            "metadata": {
                **existing_resource["metadata"],
                "labels": {"env": "dev"},
                "annotations": {GENERATED_FROM_ANNOTATION: "Service/my-service"},
            },
            "spec": {
                **existing_resource["spec"],
                "alias": "myapp.internal",
            },
        }
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            existing_resource
        )

        twingate_service_create(
            example_service_body,
            example_service_body.spec,
            "default",
            example_service_body.metadata,
            MagicMock(),
            Reason.UPDATE,
        )

        k8s_customobjects_client_mock.replace_namespaced_custom_object.assert_called_once_with(
            "twingate.com",
            "v1beta",
            "default",
            "twingateresources",
            "my-service-resource",
            updated_resource,
        )
        k8s_customobjects_client_mock.create_namespaced_custom_object.assert_not_called()

    @pytest.mark.parametrize(
        ("type_annotation", "existing_type", "new_type"),
        [
            ("WebApp", "Network", "WebApp"),
            # Removing the annotation falls back to the CRD's Network default.
            (None, "WebApp", "Network"),
        ],
    )
    def test_resource_type_change_deletes_twingate_resource(
        self,
        example_webapp_service_body,
        kopf_handler_runner,
        kopf_warn_mock,
        k8s_customobjects_client_mock,
        type_annotation,
        existing_type,
        new_type,
    ):
        annotations = example_webapp_service_body.metadata["annotations"]
        if type_annotation:
            annotations["resource.twingate.com/type"] = type_annotation
        else:
            del annotations["resource.twingate.com/type"]
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = {
            "metadata": {
                "name": "web-app-resource",
                "uid": "tr-uid",
                "labels": {},
                "ownerReferences": [owner_ref(example_webapp_service_body)],
            },
            "spec": {"id": "1", "name": "web-app-resource", "type": existing_type},
        }

        with pytest.raises(kopf.TemporaryError, match=rf"recreate it as {new_type}"):
            twingate_service_create(
                example_webapp_service_body,
                example_webapp_service_body.spec,
                "default",
                example_webapp_service_body.metadata,
                MagicMock(),
                Reason.UPDATE,
            )

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_called_once_with(
            "twingate.com",
            "v1beta",
            "default",
            "twingateresources",
            "web-app-resource",
            body=delete_options("tr-uid"),
        )
        k8s_customobjects_client_mock.replace_namespaced_custom_object.assert_not_called()
        k8s_customobjects_client_mock.create_namespaced_custom_object.assert_not_called()


class TestTwingateServiceAnnotationRemoved:
    def test_deletes_twingate_resource_when_it_exists(
        self, example_service_body, kopf_handler_runner, k8s_customobjects_client_mock
    ):
        existing_resource = {
            "metadata": {
                "name": "my-service-resource",
                "uid": "tr-uid",
                "ownerReferences": [owner_ref(example_service_body)],
            },
            "spec": {"id": "1", "name": "my-service-resource"},
        }
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            existing_resource
        )

        twingate_service_annotation_removed(
            example_service_body,
            example_service_body.spec,
            "default",
            example_service_body.metadata,
            MagicMock(),
        )

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_called_once_with(
            "twingate.com",
            "v1beta",
            "default",
            "twingateresources",
            "my-service-resource",
            body=delete_options("tr-uid"),
        )

    def test_does_not_delete_kubernetes_twingate_resource(
        self, example_service_body, kopf_handler_runner, k8s_customobjects_client_mock
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = {
            "metadata": {
                "name": "my-service-resource",
                "ownerReferences": [owner_ref(example_service_body)],
            },
            "spec": {
                "id": "1",
                "name": "my-service-resource",
                "type": ResourceType.KUBERNETES,
            },
        }

        twingate_service_annotation_removed(
            example_service_body,
            example_service_body.spec,
            "default",
            example_service_body.metadata,
            MagicMock(),
        )

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_not_called()

    def test_does_not_delete_when_twingate_resource_does_not_exist(
        self, example_service_body, kopf_handler_runner, k8s_customobjects_client_mock
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = None

        twingate_service_annotation_removed(
            example_service_body,
            example_service_body.spec,
            "default",
            example_service_body.metadata,
            MagicMock(),
        )

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_not_called()


INGRESS_OWNER_REF = {
    "apiVersion": "networking.k8s.io/v1",
    "kind": "Ingress",
    "name": "my",
    "uid": "ingress-uid",
    "controller": True,
    "blockOwnerDeletion": True,
}


def stale_ref(body: kopf.Body) -> dict:
    return {**owner_ref(body), "uid": "previous-uid"}


def existing_tr(name: str, owner_refs: list[dict] | None, **spec) -> dict:
    metadata: dict = {
        "name": name,
        "uid": "tr-uid",
        "resourceVersion": "7",
        "labels": {},
    }
    if owner_refs is not None:
        metadata["ownerReferences"] = owner_refs
    return {
        "metadata": metadata,
        "spec": {"id": "1", "name": name, **spec},
    }


def orphaned_tr(name: str, generated_from: str) -> dict:
    tr = existing_tr(name, None)
    tr["metadata"]["annotations"] = {GENERATED_FROM_ANNOTATION: generated_from}
    return tr


class TestOwnerIdentity:
    def test_core_kind_has_no_group(self, example_service_body):
        assert owner_identity(example_service_body) == "Service/my-service"

    def test_grouped_kind_includes_group(self):
        body = kopf.Body(
            {
                "apiVersion": "networking.k8s.io/v1",
                "kind": "Ingress",
                "metadata": {"name": "web"},
            }
        )

        assert owner_identity(body) == "Ingress.networking.k8s.io/web"


class TestClassifyChildOwnership:
    @pytest.mark.parametrize(
        ("refs", "expected"),
        [
            pytest.param("owned", ChildOwnership.OWNED, id="owned"),
            pytest.param("owned+other", ChildOwnership.OWNED, id="owned-among-others"),
            pytest.param("stale+owned", ChildOwnership.OWNED, id="owned-wins-stale"),
            pytest.param("stale", ChildOwnership.STALE, id="stale"),
            pytest.param("ingress", ChildOwnership.FOREIGN, id="same-name-other-kind"),
            pytest.param("other-svc", ChildOwnership.FOREIGN, id="other-service"),
            pytest.param("none", ChildOwnership.UNOWNED, id="no-key"),
            pytest.param("empty", ChildOwnership.UNOWNED, id="empty-list"),
        ],
    )
    def test_classify(self, example_service_body, refs, expected):
        ref = owner_ref(example_service_body)
        other_svc = {**ref, "name": "other", "uid": "other-uid"}
        refs_by_case = {
            "owned": [ref],
            "owned+other": [INGRESS_OWNER_REF, ref],
            "stale+owned": [stale_ref(example_service_body), ref],
            "stale": [stale_ref(example_service_body)],
            "ingress": [{**INGRESS_OWNER_REF, "name": "my-service"}],
            "other-svc": [other_svc],
            "none": None,
            "empty": [],
        }
        child = existing_tr("my-service-resource", refs_by_case[refs])

        assert classify_child_ownership(child, example_service_body) == expected

    def test_orphan_generated_from_this_owner(self, example_service_body):
        child = orphaned_tr("my-service-resource", "Service/my-service")

        assert (
            classify_child_ownership(child, example_service_body)
            == ChildOwnership.ORPHANED
        )

    @pytest.mark.parametrize(
        "generated_from",
        [
            pytest.param("Service/other", id="other-name"),
            pytest.param("Ingress.networking.k8s.io/my-service", id="other-kind"),
            pytest.param("", id="empty"),
        ],
    )
    def test_orphan_generated_from_another_object_is_unowned(
        self, example_service_body, generated_from
    ):
        child = orphaned_tr("my-service-resource", generated_from)

        assert (
            classify_child_ownership(child, example_service_body)
            == ChildOwnership.UNOWNED
        )

    def test_owner_references_take_precedence_over_generated_from(
        self, example_service_body
    ):
        child = orphaned_tr("my-service-resource", "Service/my-service")
        child["metadata"]["ownerReferences"] = [INGRESS_OWNER_REF]

        assert (
            classify_child_ownership(child, example_service_body)
            == ChildOwnership.FOREIGN
        )

    def test_no_metadata_is_unowned(self, example_service_body):
        assert (
            classify_child_ownership({}, example_service_body) == ChildOwnership.UNOWNED
        )

    def test_owner_without_uid_is_never_owned(self, example_service_body):
        raw = dict(example_service_body)
        raw["metadata"] = {k: v for k, v in raw["metadata"].items() if k != "uid"}
        owner = kopf.Body(raw)
        # A ref with no uid must not match an owner with no uid (None == None).
        child = existing_tr("my-service-resource", [{"kind": "Ingress", "name": "x"}])

        assert classify_child_ownership(child, owner) == ChildOwnership.FOREIGN


class TestMergeOwnerReferences:
    def test_swaps_stale_reference_and_keeps_others(self, example_service_body):
        other = {**INGRESS_OWNER_REF, "controller": False}
        merged = merge_owner_references(
            [stale_ref(example_service_body), other], example_service_body
        )

        assert merged == [owner_ref(example_service_body), other]

    def test_appends_when_missing(self, example_service_body):
        other = {**INGRESS_OWNER_REF, "controller": False}
        assert merge_owner_references([other], example_service_body) == [
            other,
            owner_ref(example_service_body),
        ]

    def test_drops_duplicates_and_is_idempotent(self, example_service_body):
        refs = [stale_ref(example_service_body), owner_ref(example_service_body)]
        merged = merge_owner_references(refs, example_service_body)

        assert merged == [owner_ref(example_service_body)]
        assert merge_owner_references(merged, example_service_body) == merged
        assert sum(1 for r in merged if r.get("controller")) == 1


class TestCreateOrReplaceOwnership:
    def call(self, body, existing, child=None, retry=0):
        child = child or service_to_twingate_resource(body, "default")
        create_or_replace_twingate_resource(
            kubernetes.client.CustomObjectsApi(),
            "default",
            child,
            existing,
            owner_body=body,
            logger=MagicMock(),
            event_reason="test",
            retry=retry,
        )

    def assert_no_writes(self, client_mock):
        client_mock.replace_namespaced_custom_object.assert_not_called()
        client_mock.create_namespaced_custom_object.assert_not_called()
        client_mock.delete_namespaced_custom_object.assert_not_called()

    @pytest.mark.parametrize(
        "refs",
        [
            pytest.param([{**INGRESS_OWNER_REF, "name": "my"}], id="ingress-owned"),
            pytest.param(None, id="unowned"),
        ],
    )
    def test_refuses_resource_not_owned(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock, refs
    ):
        existing = existing_tr("my-service-resource", refs)

        with pytest.raises(kopf.TemporaryError, match="is not owned by Service"):
            self.call(example_service_body, existing)

        self.assert_no_writes(k8s_customobjects_client_mock)

    def test_unowned_message_explains_how_to_adopt(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        with pytest.raises(kopf.TemporaryError) as exc_info:
            self.call(example_service_body, existing_tr("my-service-resource", None))

        assert "add an ownerReference" in str(exc_info.value)
        assert exc_info.value.delay == 300

    def test_type_change_does_not_delete_foreign_resource(
        self,
        example_webapp_service_body,
        kopf_info_mock,
        kopf_warn_mock,
        k8s_customobjects_client_mock,
    ):
        existing = existing_tr(
            "web-app-resource",
            [{**INGRESS_OWNER_REF, "name": "web-app"}],
            type="Network",
        )

        with pytest.raises(kopf.TemporaryError, match="is not owned"):
            self.call(example_webapp_service_body, existing)

        self.assert_no_writes(k8s_customobjects_client_mock)

    def test_type_change_does_not_delete_unowned_kubernetes_resource(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        existing = existing_tr(
            "my-service-resource", None, type=ResourceType.KUBERNETES
        )

        with pytest.raises(kopf.TemporaryError, match="is not owned"):
            self.call(example_service_body, existing)

        self.assert_no_writes(k8s_customobjects_client_mock)

    def test_stale_owner_is_adopted_in_place(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        existing = existing_tr("my-service-resource", [stale_ref(example_service_body)])

        self.call(example_service_body, existing)

        replaced = (
            k8s_customobjects_client_mock.replace_namespaced_custom_object.call_args[0][
                5
            ]
        )
        assert replaced["metadata"]["ownerReferences"] == [
            owner_ref(example_service_body)
        ]
        assert replaced["metadata"]["resourceVersion"] == "7"
        assert replaced["spec"]["id"] == "1"
        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_not_called()
        assert "Adopted TwingateResource" in kopf_info_mock.call_args.kwargs["message"]

    def test_orphan_is_adopted_in_place(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        # `kubectl delete service --cascade=orphan` strips the reference, and the
        # Service is then recreated.
        existing = orphaned_tr("my-service-resource", "Service/my-service")

        self.call(example_service_body, existing)

        replaced = (
            k8s_customobjects_client_mock.replace_namespaced_custom_object.call_args[0][
                5
            ]
        )
        assert replaced["metadata"]["ownerReferences"] == [
            owner_ref(example_service_body)
        ]
        assert replaced["metadata"]["annotations"] == {
            GENERATED_FROM_ANNOTATION: "Service/my-service"
        }
        assert replaced["spec"]["id"] == "1"
        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_not_called()
        assert kopf_info_mock.call_args.kwargs["message"] == (
            "Adopted orphaned TwingateResource my-service-resource, generated from "
            "Service/my-service"
        )

    def test_refuses_orphan_of_another_object(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        existing = orphaned_tr("my-service-resource", "Service/other")

        with pytest.raises(kopf.TemporaryError, match="is not owned by Service"):
            self.call(example_service_body, existing)

        self.assert_no_writes(k8s_customobjects_client_mock)

    def test_replace_keeps_other_annotations(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        existing = existing_tr("my-service-resource", [owner_ref(example_service_body)])
        existing["metadata"]["annotations"] = {"example.com/note": "keep"}

        self.call(example_service_body, existing)

        replaced = (
            k8s_customobjects_client_mock.replace_namespaced_custom_object.call_args[0][
                5
            ]
        )
        assert replaced["metadata"]["annotations"] == {
            "example.com/note": "keep",
            GENERATED_FROM_ANNOTATION: "Service/my-service",
        }

    @pytest.mark.parametrize(("retry", "delay"), [(0, 10), (2, 30), (10, 60)])
    def test_terminating_resource_waits(
        self,
        example_webapp_service_body,
        kopf_info_mock,
        k8s_customobjects_client_mock,
        retry,
        delay,
    ):
        # Even a type change (which would delete) must not touch a dying object.
        existing = existing_tr(
            "web-app-resource",
            [owner_ref(example_webapp_service_body)],
            type="Network",
        )
        existing["metadata"]["deletionTimestamp"] = "2026-12-07T00:00:00Z"
        existing["metadata"]["finalizers"] = ["twingate.com/finalizer"]

        with pytest.raises(kopf.TemporaryError, match="is being deleted") as exc_info:
            self.call(example_webapp_service_body, existing, retry=retry)

        assert "twingate.com/finalizer" in str(exc_info.value)
        assert exc_info.value.delay == delay
        self.assert_no_writes(k8s_customobjects_client_mock)

    def test_terminating_foreign_resource_waits_rather_than_refuses(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        existing = existing_tr("my-service-resource", None)
        existing["metadata"]["deletionTimestamp"] = "2026-12-07T00:00:00Z"

        with pytest.raises(kopf.TemporaryError, match="is being deleted"):
            self.call(example_service_body, existing)

    @pytest.mark.parametrize("status", [404, 409])
    def test_replace_conflict_retries(
        self,
        example_service_body,
        kopf_info_mock,
        k8s_customobjects_client_mock,
        status,
    ):
        k8s_customobjects_client_mock.replace_namespaced_custom_object.side_effect = (
            api_exception(status)
        )
        existing = existing_tr("my-service-resource", [owner_ref(example_service_body)])

        with pytest.raises(kopf.TemporaryError, match="changed while updating"):
            self.call(example_service_body, existing)

    def test_replace_other_error_propagates(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        k8s_customobjects_client_mock.replace_namespaced_custom_object.side_effect = (
            api_exception(500)
        )
        existing = existing_tr("my-service-resource", [owner_ref(example_service_body)])

        with pytest.raises(kubernetes.client.exceptions.ApiException):
            self.call(example_service_body, existing)

    def test_create_conflict_retries(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        k8s_customobjects_client_mock.create_namespaced_custom_object.side_effect = (
            api_exception(409)
        )

        with pytest.raises(kopf.TemporaryError, match="created concurrently"):
            self.call(example_service_body, None)

    def test_create_other_error_propagates(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        k8s_customobjects_client_mock.create_namespaced_custom_object.side_effect = (
            api_exception(500)
        )

        with pytest.raises(kubernetes.client.exceptions.ApiException):
            self.call(example_service_body, None)


class TestServiceAnnotationRemovedOwnership:
    def call(self, body):
        twingate_service_annotation_removed(
            body, body.spec, "default", body.metadata, MagicMock()
        )

    @pytest.mark.parametrize(
        "refs",
        [
            pytest.param([{**INGRESS_OWNER_REF, "name": "my"}], id="ingress-owned"),
            pytest.param(None, id="unowned"),
        ],
    )
    def test_does_not_delete_resource_it_does_not_own(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock, refs
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            existing_tr("my-service-resource", refs)
        )

        self.call(example_service_body)

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_not_called()
        assert "Not deleting" in kopf_info_mock.call_args.kwargs["message"]

    def test_does_not_delete_terminating_resource(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        existing = existing_tr("my-service-resource", [owner_ref(example_service_body)])
        existing["metadata"]["deletionTimestamp"] = "2026-12-07T00:00:00Z"
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            existing
        )

        self.call(example_service_body)

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_not_called()

    def test_deletes_orphan_generated_from_this_service(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            orphaned_tr("my-service-resource", "Service/my-service")
        )

        self.call(example_service_body)

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_called_once_with(
            "twingate.com",
            "v1beta",
            "default",
            "twingateresources",
            "my-service-resource",
            body=delete_options("tr-uid"),
        )

    def test_deletes_resource_left_by_previous_owner(
        self, example_service_body, kopf_info_mock, k8s_customobjects_client_mock
    ):
        k8s_customobjects_client_mock.get_namespaced_custom_object.return_value = (
            existing_tr("my-service-resource", [stale_ref(example_service_body)])
        )

        self.call(example_service_body)

        k8s_customobjects_client_mock.delete_namespaced_custom_object.assert_called_once_with(
            "twingate.com",
            "v1beta",
            "default",
            "twingateresources",
            "my-service-resource",
            body=ANY,
        )
