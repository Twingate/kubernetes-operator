from unittest.mock import patch

import pytest
from pydantic import ValidationError

from app.crds import (
    PostgreSQLAuth,
    ProtocolPolicy,
    ProtocolRange,
    ResourceDownstream,
    ResourcePostgres,
    ResourceProtocol,
    ResourceSpec,
    ResourceType,
    ResourceUpstream,
    TLSClientMode,
    TLSServerMode,
    TwingateResourceCRD,
    _KubernetesObjectRef,
)


@pytest.fixture
def sample_network_resource_object():
    return {
        "apiVersion": "twingate.com/v1",
        "kind": "TwingateResource",
        "metadata": {
            "annotations": {
                "kopf.zalando.org/last-handled-configuration": '{"spec":{"address":"my.default.cluster.local","id":"UmVzb3VyY2U6OTM3Mzkw","name":"My K8S Resource"}}\n'
            },
            "creationTimestamp": "2023-09-29T16:44:14Z",
            "finalizers": ["kopf.zalando.org/KopfFinalizerMarker"],
            "generation": 3,
            "managedFields": [
                {
                    "apiVersion": "twingate.com/v1",
                    "fieldsType": "FieldsV1",
                    "fieldsV1": {
                        "f:metadata": {
                            "f:annotations": {
                                ".": {},
                                "f:kopf.zalando.org/last-handled-configuration": {},
                            },
                            "f:finalizers": {
                                ".": {},
                                'v:"kopf.zalando.org/KopfFinalizerMarker"': {},
                            },
                        },
                        "f:spec": {"f:id": {}},
                        "f:status": {
                            ".": {},
                            "f:twingate_resource_create": {
                                ".": {},
                                "f:created_at": {},
                                "f:twingate_id": {},
                                "f:updated_at": {},
                            },
                            "f:twingate_resource_update": {
                                ".": {},
                                "f:created_at": {},
                                "f:twingate_id": {},
                                "f:updated_at": {},
                            },
                        },
                    },
                    "manager": "kopf",
                    "operation": "Update",
                    "time": "2023-09-29T16:44:14Z",
                },
                {
                    "apiVersion": "twingate.com/v1",
                    "fieldsType": "FieldsV1",
                    "fieldsV1": {"f:spec": {".": {}, "f:address": {}, "f:name": {}}},
                    "manager": "kubectl-create",
                    "operation": "Update",
                    "time": "2023-09-29T16:44:14Z",
                },
            ],
            "name": "foo",
            "namespace": "default",
            "resourceVersion": "603560",
            "uid": "c560d138-a93a-4463-8b44-d7717851a265",
        },
        "spec": {
            "address": "my.default.cluster.local",
            "id": "UmVzb3VyY2U6OTM3Mzkw",
            "name": "My K8S Resource",
            "protocols": {
                "tcp": {"policy": "RESTRICTED", "ports": [{"start": 80, "end": 80}]}
            },
            "type": ResourceType.NETWORK,
        },
        "status": {
            "twingate_resource_create": {
                "created_at": "2023-09-29T16:44:14.480198+00:00",
                "twingate_id": "UmVzb3VyY2U6OTM3Mzkw",
                "updated_at": "2023-09-29T16:44:14.480222+00:00",
            },
            "twingate_resource_update": {
                "created_at": "2023-09-29T16:44:14.480198+00:00",
                "twingate_id": "UmVzb3VyY2U6OTM3Mzkw",
                "updated_at": "2023-09-29T16:44:14.793943+00:00",
            },
        },
    }


@pytest.fixture
def sample_kubernetes_resource_object():
    return {
        "apiVersion": "twingate.com/v1",
        "kind": "TwingateResource",
        "metadata": {
            "annotations": {
                "kopf.zalando.org/last-handled-configuration": '{"spec":{"address":"my.default.cluster.local","id":"UmVzb3VyY2U6OTM3Mzkw","name":"My K8S Resource"}}\n'
            },
            "creationTimestamp": "2023-09-29T16:44:14Z",
            "finalizers": ["kopf.zalando.org/KopfFinalizerMarker"],
            "generation": 3,
            "managedFields": [
                {
                    "apiVersion": "twingate.com/v1",
                    "fieldsType": "FieldsV1",
                    "fieldsV1": {
                        "f:metadata": {
                            "f:annotations": {
                                ".": {},
                                "f:kopf.zalando.org/last-handled-configuration": {},
                            },
                            "f:finalizers": {
                                ".": {},
                                'v:"kopf.zalando.org/KopfFinalizerMarker"': {},
                            },
                        },
                        "f:spec": {"f:id": {}},
                        "f:status": {
                            ".": {},
                            "f:twingate_resource_create": {
                                ".": {},
                                "f:created_at": {},
                                "f:twingate_id": {},
                                "f:updated_at": {},
                            },
                            "f:twingate_resource_update": {
                                ".": {},
                                "f:created_at": {},
                                "f:twingate_id": {},
                                "f:updated_at": {},
                            },
                        },
                    },
                    "manager": "kopf",
                    "operation": "Update",
                    "time": "2023-09-29T16:44:14Z",
                },
                {
                    "apiVersion": "twingate.com/v1",
                    "fieldsType": "FieldsV1",
                    "fieldsV1": {"f:spec": {".": {}, "f:address": {}, "f:name": {}}},
                    "manager": "kubectl-create",
                    "operation": "Update",
                    "time": "2023-09-29T16:44:14Z",
                },
            ],
            "name": "foo",
            "namespace": "default",
            "resourceVersion": "603560",
            "uid": "c560d138-a93a-4463-8b44-d7717851a265",
        },
        "spec": {
            "address": "my.default.cluster.local",
            "id": "UmVzb3VyY2U6OTM3Mzkw",
            "name": "My K8S Resource",
            "type": ResourceType.KUBERNETES,
            "gatewayRef": {"name": "my-gateway", "namespace": "twingate"},
        },
        "status": {
            "twingate_resource_create": {
                "created_at": "2023-09-29T16:44:14.480198+00:00",
                "twingate_id": "UmVzb3VyY2U6OTM3Mzkw",
                "updated_at": "2023-09-29T16:44:14.480222+00:00",
            },
            "twingate_resource_update": {
                "created_at": "2023-09-29T16:44:14.480198+00:00",
                "twingate_id": "UmVzb3VyY2U6OTM3Mzkw",
                "updated_at": "2023-09-29T16:44:14.793943+00:00",
            },
        },
    }


def test_deserialization(sample_network_resource_object):
    crd = TwingateResourceCRD(**sample_network_resource_object)
    assert crd.spec.id == "UmVzb3VyY2U6OTM3Mzkw"
    assert crd.spec.address == "my.default.cluster.local"
    assert crd.spec.name == "My K8S Resource"
    assert crd.metadata.name == "foo"
    assert crd.metadata.uid == "c560d138-a93a-4463-8b44-d7717851a265"


def test_empty_alias_is_rejected(sample_network_resource_object):
    sample_network_resource_object["spec"]["alias"] = ""
    with pytest.raises(ValueError, match=r"alias"):
        TwingateResourceCRD(**sample_network_resource_object)


def test_remote_network_id_defaults_to_settings(sample_network_resource_object):
    sample_network_resource_object["spec"].pop("remoteNetworkId", None)
    crd = TwingateResourceCRD(**sample_network_resource_object)
    # `_mock_settings` (app/conftest.py) sets the operator-wide default.
    assert crd.spec.remote_network_id == "UmVtb3RlTmV0d29yazoxMjMK"


def test_remote_network_id_override(sample_network_resource_object):
    sample_network_resource_object["spec"]["remoteNetworkId"] = (
        "UmVtb3RlTmV0d29yazo5OTkK"
    )
    crd = TwingateResourceCRD(**sample_network_resource_object)
    assert crd.spec.remote_network_id == "UmVtb3RlTmV0d29yazo5OTkK"


def test_is_browser_shortcut_enabled_disallowed_on_wildcard_resource():
    with pytest.raises(ValueError, match=r"isBrowserShortcutEnabled"):
        TwingateResourceCRD(
            apiVersion="twingate.com/v1",
            kind="TwingateResource",
            spec={
                "address": "my*.default.cluster.local",
                "id": "UmVzb3VyY2U6OTM3Mzkw",
                "name": "My K8S Resource",
                "isBrowserShortcutEnabled": True,
            },
        )


def test_resourceprotocols_validation():
    with pytest.raises(ValueError, match=r"ports can't be set"):
        TwingateResourceCRD(
            apiVersion="twingate.com/v1",
            kind="TwingateResource",
            spec={
                "address": "my.default.cluster.local",
                "id": "UmVzb3VyY2U6OTM3Mzkw",
                "name": "My K8S Resource",
                "protocols": {
                    "tcp": {"policy": "ALLOW_ALL", "ports": [{"start": 80, "end": 80}]}
                },
            },
        )


def test_resourceprotocol_ports_validation():
    with pytest.raises(
        ValueError, match=r"Input should be less than or equal to 65535"
    ):
        TwingateResourceCRD(
            apiVersion="twingate.com/v1",
            kind="TwingateResource",
            spec={
                "address": "my.default.cluster.local",
                "id": "UmVzb3VyY2U6OTM3Mzkw",
                "name": "My K8S Resource",
                "protocols": {
                    "tcp": {
                        "policy": "RESTRICTED",
                        "ports": [{"start": 1_000_000, "end": 80}],
                    }
                },
            },
        )

    with pytest.raises(ValueError, match=r"Input should be greater than or equal to 1"):
        TwingateResourceCRD(
            apiVersion="twingate.com/v1",
            kind="TwingateResource",
            spec={
                "address": "my.default.cluster.local",
                "id": "UmVzb3VyY2U6OTM3Mzkw",
                "name": "My K8S Resource",
                "protocols": {
                    "tcp": {"policy": "RESTRICTED", "ports": [{"start": -1, "end": 80}]}
                },
            },
        )

    with pytest.raises(
        ValueError, match=r"Start port value must be less or equal to end port value"
    ):
        TwingateResourceCRD(
            apiVersion="twingate.com/v1",
            kind="TwingateResource",
            spec={
                "address": "my.default.cluster.local",
                "id": "UmVzb3VyY2U6OTM3Mzkw",
                "name": "My K8S Resource",
                "protocols": {
                    "tcp": {
                        "policy": "RESTRICTED",
                        "ports": [{"start": 8080, "end": 7080}],
                    }
                },
            },
        )


class TestResourceProtocolNormalizePort:
    def test_sorted_and_merged(self):
        protocol = ResourceProtocol(
            policy=ProtocolPolicy.RESTRICTED,
            ports=[
                ProtocolRange(start=443, end=443),
                ProtocolRange(start=80, end=80),
                ProtocolRange(start=81, end=81),
            ],
        )
        assert protocol.ports == [
            ProtocolRange(start=80, end=81),
            ProtocolRange(start=443, end=443),
        ]

    def test_overlapping_ports_merged(self):
        protocol = ResourceProtocol(
            policy=ProtocolPolicy.RESTRICTED,
            ports=[ProtocolRange(start=80, end=90), ProtocolRange(start=85, end=100)],
        )
        assert protocol.ports == [ProtocolRange(start=80, end=100)]

    def test_disjoint_ports_stay_separate(self):
        protocol = ResourceProtocol(
            policy=ProtocolPolicy.RESTRICTED,
            ports=[ProtocolRange(start=80, end=80), ProtocolRange(start=443, end=443)],
        )
        assert protocol.ports == [
            ProtocolRange(start=80, end=80),
            ProtocolRange(start=443, end=443),
        ]

    def test_single_port_unchanged(self):
        protocol = ResourceProtocol(
            policy=ProtocolPolicy.RESTRICTED,
            ports=[ProtocolRange(start=8080, end=8080)],
        )
        assert protocol.ports == [ProtocolRange(start=8080, end=8080)]

    def test_empty_ports_unchanged(self):
        protocol = ResourceProtocol(policy=ProtocolPolicy.RESTRICTED, ports=[])
        assert protocol.ports == []


def test_network_resource_spec_to_graphql_arguments(sample_network_resource_object):
    resource_spec = ResourceSpec(
        **sample_network_resource_object["spec"],
        sync_labels=True,
    )
    graphql_arguments = resource_spec.to_graphql_arguments(
        labels={"key": "value"}, owner_namespace="default", exclude={"id"}
    )

    assert graphql_arguments == {
        "name": "My K8S Resource",
        "address": "my.default.cluster.local",
        "alias": None,
        "remote_network_id": "UmVtb3RlTmV0d29yazoxMjMK",
        "security_policy_id": None,
        "is_visible": True,
        "is_browser_shortcut_enabled": True,
        "protocols": {
            "allowIcmp": True,
            "tcp": {"policy": "RESTRICTED", "ports": [{"start": 80, "end": 80}]},
            "udp": {"policy": "ALLOW_ALL", "ports": []},
        },
        "tags": [{"key": "key", "value": "value"}],
    }


def test_kubernetes_resource_spec_to_graphql_arguments(
    sample_kubernetes_resource_object,
):
    resource_spec = ResourceSpec(
        **sample_kubernetes_resource_object["spec"],
        sync_labels=True,
    )
    with patch(
        "app.crds.resolve_ref_to_twingate_id", return_value="R2F0ZXdheTo5Nwo="
    ) as resolve_mock:
        graphql_arguments = resource_spec.to_graphql_arguments(
            labels={"key": "value"}, owner_namespace="default", exclude={"id"}
        )

    resolve_mock.assert_called_once_with("twingategateways", "twingate", "my-gateway")
    assert graphql_arguments == {
        "name": "My K8S Resource",
        "address": "my.default.cluster.local",
        "alias": None,
        "remote_network_id": "UmVtb3RlTmV0d29yazoxMjMK",
        "security_policy_id": None,
        "is_visible": True,
        "tags": [{"key": "key", "value": "value"}],
        "gateway_id": "R2F0ZXdheTo5Nwo=",
    }
    assert "gateway_ref" not in graphql_arguments
    assert "protocols" not in graphql_arguments


def test_kubernetes_resource_requires_gateway_ref():
    with pytest.raises(ValueError, match="Kubernetes resources require `gatewayRef`"):
        ResourceSpec(
            name="My K8S Resource",
            address="kubernetes.default.svc.cluster.local",
            type=ResourceType.KUBERNETES,
        )


def test_kubernetes_resource_accepts_gateway_ref():
    resource_spec = ResourceSpec(
        name="My K8S Resource",
        address="kubernetes.default.svc.cluster.local",
        type=ResourceType.KUBERNETES,
        gateway_ref=_KubernetesObjectRef(name="my-gateway"),
    )
    assert resource_spec.gateway_ref is not None


@pytest.mark.parametrize(
    "resource_type", [ResourceType.KUBERNETES, ResourceType.WEB_APP]
)
def test_non_network_resource_rejects_protocols(resource_type):
    with pytest.raises(ValueError, match="Only Network resources can set `protocols`"):
        ResourceSpec(
            name="My Resource",
            address="foo.default.cluster.local",
            type=resource_type,
            protocols={
                "tcp": {"policy": "RESTRICTED", "ports": [{"start": 443, "end": 443}]}
            },
        )


def test_network_resource_rejects_gateway_ref():
    with pytest.raises(ValueError, match="Network resources cannot set `gatewayRef`"):
        ResourceSpec(
            name="My Network Resource",
            address="my.default.cluster.local",
            type=ResourceType.NETWORK,
            gateway_ref=_KubernetesObjectRef(name="my-gateway"),
        )


def test_web_app_resource_requires_gateway_ref():
    with pytest.raises(ValueError, match="WebApp resources require `gatewayRef`"):
        ResourceSpec(
            name="My WebApp Resource",
            address="webapp.default.cluster.local",
            type=ResourceType.WEB_APP,
        )


def test_web_app_resource_requires_downstream_and_upstream():
    with pytest.raises(
        ValueError, match="WebApp resources require `downstream` and `upstream`"
    ):
        ResourceSpec(
            name="My WebApp Resource",
            address="webapp.default.cluster.local",
            type=ResourceType.WEB_APP,
            gateway_ref=_KubernetesObjectRef(name="my-gateway"),
        )


def test_network_resource_rejects_downstream_and_upstream():
    with pytest.raises(ValueError, match="Network resources cannot set `downstream`"):
        ResourceSpec(
            name="My Network Resource",
            address="network.default.cluster.local",
            downstream=ResourceDownstream(port=80),
            upstream=ResourceUpstream(port=8080),
        )


@pytest.mark.parametrize(
    "resource_type",
    [ResourceType.NETWORK, ResourceType.KUBERNETES, ResourceType.POSTGRESQL],
)
def test_non_web_app_resource_rejects_request_header_rewrites(resource_type):
    with pytest.raises(
        ValueError, match="Only WebApp resources can set `requestHeaderRewrites`"
    ):
        ResourceSpec(
            name="My Resource",
            address="foo.default.cluster.local",
            type=resource_type,
            request_header_rewrites=[{"name": "X-Foo", "value": "bar"}],
        )


def test_web_app_resource_spec_to_graphql_arguments():
    resource_spec = ResourceSpec(
        name="My WebApp Resource",
        address="webapp.default.cluster.local",
        type=ResourceType.WEB_APP,
        gateway_ref=_KubernetesObjectRef(name="my-gateway", namespace="twingate"),
        downstream=ResourceDownstream(port=443, tls_mode=TLSServerMode.TLS13),
        upstream=ResourceUpstream(port=8443, tls_mode=TLSClientMode.VERIFY_FULL),
        request_header_rewrites=[{"name": "X-Forwarded-Host", "value": "web-app.int"}],
    )

    with patch(
        "app.crds.resolve_ref_to_twingate_id", return_value="R2F0ZXdheTo5Nwo="
    ) as resolve_mock:
        graphql_arguments = resource_spec.to_graphql_arguments(
            labels={"key": "value"}, owner_namespace="default", exclude={"id"}
        )

    resolve_mock.assert_called_once_with("twingategateways", "twingate", "my-gateway")
    assert graphql_arguments["gateway_id"] == "R2F0ZXdheTo5Nwo="
    assert graphql_arguments["downstream"] == {"port": 443, "tlsMode": "TLS13"}
    assert graphql_arguments["upstream"] == {"port": 8443, "tlsMode": "VERIFY_FULL"}
    assert graphql_arguments["request_header_rewrites"] == [
        {"key": "X-Forwarded-Host", "value": "web-app.int"}
    ]
    assert "proxy_address" not in graphql_arguments
    assert "gateway_ref" not in graphql_arguments
    assert "type" not in graphql_arguments
    assert "protocols" not in graphql_arguments


def test_web_app_resource_spec_to_graphql_arguments_without_header_rewrites():
    resource_spec = ResourceSpec(
        name="My WebApp Resource",
        address="webapp.default.cluster.local",
        type=ResourceType.WEB_APP,
        gateway_ref=_KubernetesObjectRef(name="my-gateway"),
        downstream=ResourceDownstream(port=80),
        upstream=ResourceUpstream(port=8080),
    )

    with patch("app.crds.resolve_ref_to_twingate_id", return_value="gw-1"):
        graphql_arguments = resource_spec.to_graphql_arguments(
            labels={}, owner_namespace="default"
        )

    assert graphql_arguments["request_header_rewrites"] == []


def test_web_app_resource_spec_to_graphql_arguments_defaults_tls_mode_to_none():
    resource_spec = ResourceSpec(
        name="My WebApp Resource",
        address="webapp.default.cluster.local",
        type=ResourceType.WEB_APP,
        gateway_ref=_KubernetesObjectRef(name="my-gateway"),
        downstream=ResourceDownstream(port=80),
        upstream=ResourceUpstream(port=8080),
    )

    with patch("app.crds.resolve_ref_to_twingate_id", return_value="gw-1"):
        graphql_arguments = resource_spec.to_graphql_arguments(
            labels={}, owner_namespace="default"
        )

    assert graphql_arguments["downstream"] == {"port": 80, "tlsMode": "NONE"}
    assert graphql_arguments["upstream"] == {"port": 8080, "tlsMode": "NONE"}


@pytest.mark.parametrize(
    ("field", "tls_mode"),
    [("downstream", "VERIFY_FULL"), ("upstream", "TLS13")],
)
def test_web_app_resource_spec_rejects_invalid_tls_mode(field, tls_mode):
    endpoints = {"downstream": {"port": 80}, "upstream": {"port": 8080}}
    endpoints[field]["tlsMode"] = tls_mode

    with pytest.raises(ValueError, match=f"{field}.tlsMode"):
        ResourceSpec(
            name="My WebApp Resource",
            address="webapp.default.cluster.local",
            type=ResourceType.WEB_APP,
            gateway_ref=_KubernetesObjectRef(name="my-gateway"),
            **endpoints,
        )


@pytest.fixture
def postgresql_resource_spec():
    return {
        "name": "My PostgreSQL Resource",
        "address": "postgresql.default.cluster.local",
        "type": ResourceType.POSTGRESQL,
        "gateway_ref": _KubernetesObjectRef(name="my-gateway", namespace="twingate"),
        "downstream": ResourceDownstream(port=5432),
        "upstream": ResourceUpstream(port=5433, tls_mode=TLSClientMode.VERIFY_FULL),
        "postgresql": {
            "auths": [{"password": {"user": "viewer", "credential": "prod-viewer"}}]
        },
    }


def test_postgresql_resource_requires_gateway_ref(postgresql_resource_spec):
    del postgresql_resource_spec["gateway_ref"]

    with pytest.raises(ValueError, match="PostgreSQL resources require `gatewayRef`"):
        ResourceSpec(**postgresql_resource_spec)


@pytest.mark.parametrize("field", ["downstream", "upstream"])
def test_postgresql_resource_requires_downstream_and_upstream(
    postgresql_resource_spec, field
):
    del postgresql_resource_spec[field]

    with pytest.raises(
        ValueError, match="PostgreSQL resources require `downstream` and `upstream`"
    ):
        ResourceSpec(**postgresql_resource_spec)


def test_postgresql_resource_requires_postgresql(postgresql_resource_spec):
    del postgresql_resource_spec["postgresql"]

    with pytest.raises(ValueError, match="PostgreSQL resources require `postgresql`"):
        ResourceSpec(**postgresql_resource_spec)


@pytest.mark.parametrize("postgresql", [{}, {"database": "orders"}, {"auths": []}])
def test_postgresql_resource_requires_auths(postgresql_resource_spec, postgresql):
    postgresql_resource_spec["postgresql"] = postgresql

    with pytest.raises(ValidationError, match=r"postgresql\.auths"):
        ResourceSpec(**postgresql_resource_spec)


def test_postgresql_resource_spec_rejects_empty_database(postgresql_resource_spec):
    postgresql_resource_spec["postgresql"] |= {"database": ""}

    with pytest.raises(ValidationError, match=r"postgresql\.database"):
        ResourceSpec(**postgresql_resource_spec)


def test_non_postgresql_resource_rejects_postgresql():
    with pytest.raises(
        ValueError, match="Only PostgreSQL resources can set `postgresql`"
    ):
        ResourceSpec(
            name="My Network Resource",
            address="network.default.cluster.local",
            postgresql={
                "auths": [{"password": {"user": "viewer", "credential": "prod-viewer"}}]
            },
        )


@pytest.mark.parametrize(
    "auth",
    [
        {},
        {
            "password": {"user": "viewer", "credential": "prod-viewer"},
            "awsIam": {"user": "viewer", "region": "us-east-1"},
        },
        {"kerberos": {"user": "viewer"}},
    ],
)
def test_postgresql_auth_requires_exactly_one_known_auth_type(auth):
    with pytest.raises(ValidationError):
        PostgreSQLAuth.model_validate(auth)


@pytest.mark.parametrize(
    ("auth", "expected_field"),
    [
        ({"password": {"user": "viewer", "credential": "prod-viewer"}}, "password"),
        ({"awsIam": {"user": "viewer", "region": "us-east-1"}}, "aws_iam"),
        (
            {
                "gcpIam": {
                    "impersonateServiceAccount": "a@b.iam.gserviceaccount.com",
                    "instanceId": "orders-db",
                }
            },
            "gcp_iam",
        ),
    ],
)
def test_postgresql_auth_is_chosen_by_the_key_present(auth, expected_field):
    parsed = PostgreSQLAuth.model_validate(auth)

    assert parsed.model_fields_set == {expected_field}
    assert parsed.model_dump(by_alias=True, exclude_none=True) == auth


def test_postgresql_gcp_iam_auth_normalizes_fields():
    auth = PostgreSQLAuth.model_validate(
        {
            "gcpIam": {
                "impersonateServiceAccount": " Viewer@Proj.iam.gserviceaccount.com ",
                "instanceId": " Orders-DB ",
                "projectId": " My-Project ",
            }
        }
    )

    assert auth.gcp_iam.impersonate_service_account == (
        "viewer@proj.iam.gserviceaccount.com"
    )
    assert auth.gcp_iam.instance_id == "orders-db"
    assert auth.gcp_iam.project_id == "my-project"


@pytest.mark.parametrize(
    ("auths", "expected"),
    [
        ([{"password": {"user": "viewer", "credential": "prod-viewer"}}], True),
        (
            [
                {"password": {"user": "viewer", "credential": "prod-viewer"}},
                {"password": {"user": "editor", "credential": "prod-editor"}},
            ],
            True,
        ),
        ([{"awsIam": {"user": "viewer", "region": "us-east-1"}}], False),
        (
            [
                {
                    "gcpIam": {
                        "impersonateServiceAccount": "a@b.iam.gserviceaccount.com",
                        "instanceId": "orders-db",
                    }
                }
            ],
            False,
        ),
        (
            [
                {"awsIam": {"user": "viewer", "region": "us-east-1"}},
                {
                    "gcpIam": {
                        "impersonateServiceAccount": "a@b.iam.gserviceaccount.com",
                        "instanceId": "orders-db",
                    }
                },
            ],
            False,
        ),
        (
            [
                {"password": {"user": "viewer", "credential": "prod-viewer"}},
                {"awsIam": {"user": "viewer", "region": "us-east-1"}},
            ],
            True,
        ),
    ],
)
def test_resource_postgres_has_password_auth(auths, expected):
    assert ResourcePostgres(auths=auths).has_password_auth is expected


@pytest.mark.parametrize(
    ("auth", "upstream"),
    [
        (
            {"password": {"user": "viewer", "credential": "prod-viewer"}},
            {"port": 5433, "tlsMode": "VERIFY_FULL"},
        ),
        ({"awsIam": {"user": "viewer", "region": "us-east-1"}}, {"port": 5433}),
        (
            {
                "awsIam": {
                    "user": "viewer",
                    "region": "us-east-1",
                    "assumeRoleArn": "arn:aws:iam::123456789012:role/gateway-db",
                }
            },
            {"port": 5433},
        ),
        (
            {
                "gcpIam": {
                    "impersonateServiceAccount": "viewer@proj.iam.gserviceaccount.com",
                    "instanceId": "orders-db",
                }
            },
            {"port": 5433},
        ),
        (
            {
                "gcpIam": {
                    "impersonateServiceAccount": "viewer@proj.iam.gserviceaccount.com",
                    "instanceId": "orders-db",
                    "projectId": "my-project",
                }
            },
            {"port": 5433},
        ),
    ],
)
def test_postgresql_resource_spec_to_graphql_arguments(
    postgresql_resource_spec, auth, upstream
):
    resource_spec = ResourceSpec(
        **postgresql_resource_spec
        | {"postgresql": {"database": "orders", "auths": [auth]}}
    )

    with patch(
        "app.crds.resolve_ref_to_twingate_id", return_value="R2F0ZXdheTo5Nwo="
    ) as resolve_mock:
        graphql_arguments = resource_spec.to_graphql_arguments(
            labels={"key": "value"}, owner_namespace="default", exclude={"id"}
        )

    resolve_mock.assert_called_once_with("twingategateways", "twingate", "my-gateway")
    assert graphql_arguments == {
        "name": "My PostgreSQL Resource",
        "address": "postgresql.default.cluster.local",
        "alias": None,
        "remote_network_id": "UmVtb3RlTmV0d29yazoxMjMK",
        "security_policy_id": None,
        "is_visible": True,
        "tags": [{"key": "key", "value": "value"}],
        "gateway_id": "R2F0ZXdheTo5Nwo=",
        "downstream": {"port": 5432},
        "upstream": upstream,
        "database": "orders",
        "auths": [auth],
    }


def test_postgresql_resource_spec_to_graphql_arguments_for_password_and_iam_auths(
    postgresql_resource_spec,
):
    resource_spec = ResourceSpec(
        **postgresql_resource_spec
        | {
            "postgresql": {
                "auths": [
                    {"password": {"user": "viewer", "credential": "prod-viewer"}},
                    {"awsIam": {"user": "viewer", "region": "us-east-1"}},
                ]
            }
        }
    )

    with patch("app.crds.resolve_ref_to_twingate_id", return_value="gw-1"):
        graphql_arguments = resource_spec.to_graphql_arguments(
            labels={}, owner_namespace="default"
        )

    assert graphql_arguments["upstream"] == {"port": 5433, "tlsMode": "VERIFY_FULL"}


def test_postgresql_resource_spec_to_graphql_arguments_defaults_database(
    postgresql_resource_spec,
):
    resource_spec = ResourceSpec(**postgresql_resource_spec)

    with patch("app.crds.resolve_ref_to_twingate_id", return_value="gw-1"):
        graphql_arguments = resource_spec.to_graphql_arguments(
            labels={}, owner_namespace="default"
        )

    assert graphql_arguments["database"] == "postgres"


def test_resource_spec_to_graphql_arguments_when_sync_labels_disabled(
    sample_network_resource_object,
):
    resource_spec = ResourceSpec(
        **sample_network_resource_object["spec"], sync_labels=False
    )
    graphql_arguments = resource_spec.to_graphql_arguments(
        labels={"key": "value"}, owner_namespace="default"
    )

    assert graphql_arguments["tags"] == []
