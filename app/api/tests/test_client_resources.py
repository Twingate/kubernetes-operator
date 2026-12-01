from unittest.mock import MagicMock, patch

import orjson as json
import pytest
import responses
from gql.transport.exceptions import TransportQueryError
from pydantic_core._pydantic_core import ValidationError

from app.api.client import GraphQLMutationError
from app.api.client_resources import (
    POSTGRESQL_AUTH_TYPES,
    BaseResource,
    Diff,
    NetworkResource,
    ResourceGateway,
    ResourceProtocol,
    ResourceProtocols,
)
from app.crds import (
    PostgreSQLAuth,
    PostgreSQLAWSIAMAuth,
    PostgreSQLGCPIAMAuth,
    PostgreSQLPasswordAuth,
    ProtocolPolicy,
    RequestHeaderRewrite,
    ResourceSpec,
    ResourceType,
)


def postgresql_resource_response(resource):
    typenames = {field: name for name, field in POSTGRESQL_AUTH_TYPES.items()}
    return resource.model_dump(by_alias=True) | {
        "auths": [
            {"__typename": typenames[field]}
            | getattr(auth, field).model_dump(by_alias=True)
            for auth in resource.auths
            for field in auth.model_fields_set
        ]
    }


@pytest.fixture
def mock_resource_data():
    return {
        "id": "1",
        "name": "My K8S Resource",
        "createdAt": "2021-08-18T15:00:00.000Z",
        "updatedAt": "2021-08-18T15:00:00.000Z",
        "alias": "my-k8s-resource",
        "isVisible": True,
        "address": {"type": "DNS", "value": "my-k8s-resource.default.cluster.local"},
        "remoteNetwork": {"id": "rn1"},
        "securityPolicy": {"id": "sp1"},
        "tags": [{"key": "env", "value": "dev"}],
    }


class TestBaseResourceModel:
    def test_construction(self, mock_resource_data):
        r = BaseResource(**mock_resource_data)
        for key in ["id", "name", "alias"]:
            assert getattr(r, key) == mock_resource_data[key], f"Failed for key: {key}"

        assert r.address.type == mock_resource_data["address"]["type"]
        assert r.address.value == mock_resource_data["address"]["value"]

    def test_construction_succeeds_with_no_security_policy(self, mock_resource_data):
        mock_resource_data["securityPolicy"] = None
        r = BaseResource(**mock_resource_data)
        for key in ["id", "name", "alias"]:
            assert getattr(r, key) == mock_resource_data[key], f"Failed for key: {key}"

    def test_construction_ignores_extra_params(self, mock_resource_data):
        mock_resource_data["extra"] = "extra"

        r = BaseResource(**mock_resource_data)
        for key in ["id", "name", "alias"]:
            assert getattr(r, key) == mock_resource_data[key], f"Failed for key: {key}"

        assert r.address.type == mock_resource_data["address"]["type"]
        assert r.address.value == mock_resource_data["address"]["value"]

    def test_construction_fails_on_missing_params(self, mock_resource_data):
        del mock_resource_data["name"]
        with pytest.raises(ValidationError):
            BaseResource(**mock_resource_data)

    def test_construction_fails_on_invalid_address_type(self, mock_resource_data):
        mock_resource_data["address"]["type"] = "invalid"
        with pytest.raises(ValidationError):
            BaseResource(**mock_resource_data)

    def test_get_spec_diff_with_no_diff(self, mock_resource_data):
        resource = BaseResource(**mock_resource_data)
        crd = ResourceSpec(**resource.to_spec_dict())

        assert resource.get_spec_diff(crd, owner_namespace="default") == {}

    def test_get_spec_diff(self, mock_resource_data):
        resource = BaseResource(**mock_resource_data)
        crd = ResourceSpec(
            name="new-name",
            address="new-address.internal",
            is_visible=False,
            alias="new-alias.internal",
            remote_network_id="new-rn-id",
            security_policy_id="new-sp-id",
        )

        assert resource.get_spec_diff(crd, owner_namespace="default") == {
            "name": Diff(remote="My K8S Resource", local="new-name"),
            "address": Diff(
                remote="my-k8s-resource.default.cluster.local",
                local="new-address.internal",
            ),
            "is_visible": Diff(remote=True, local=False),
            "alias": Diff(remote="my-k8s-resource", local="new-alias.internal"),
            "remote_network_id": Diff(remote="rn1", local="new-rn-id"),
            "security_policy_id": Diff(remote="sp1", local="new-sp-id"),
        }

    def test_get_spec_diff_with_empty_security_policy(self, mock_resource_data):
        resource = BaseResource(**mock_resource_data)
        crd = ResourceSpec(**resource.to_spec_dict() | {"security_policy_id": None})

        assert resource.get_spec_diff(crd, owner_namespace="default") == {
            "security_policy_id": Diff(remote=resource.security_policy.id, local=None)
        }

    def test_get_labels_diff(self, mock_resource_data):
        r = BaseResource(**mock_resource_data)
        crd_labels = {"env": "dev"}

        assert r.get_labels_diff(crd_labels) == {}

        updated_crd_labels = {"env": "prod"}

        assert r.get_labels_diff(updated_crd_labels) == {
            "tags": Diff(remote=crd_labels, local=updated_crd_labels)
        }


class TestNetworkResourceModel:
    def test_get_spec_diff_when_no_diff(self, network_resource_factory):
        resource = network_resource_factory()
        crd = resource.to_spec()

        assert resource.get_spec_diff(crd, owner_namespace="default") == {}

    def test_get_spec_diff_with_is_browser_shortcut_enabled(
        self, network_resource_factory
    ):
        resource = network_resource_factory(is_browser_shortcut_enabled=False)
        crd = resource.to_spec(is_browser_shortcut_enabled=True)

        assert resource.get_spec_diff(crd, owner_namespace="default") == {
            "is_browser_shortcut_enabled": Diff(remote=False, local=True)
        }

    def test_get_spec_diff_with_protocols(self, network_resource_factory):
        resource = network_resource_factory()
        crd_protocols = ResourceProtocols(
            tcp=ResourceProtocol(policy=ProtocolPolicy.RESTRICTED)
        ).model_dump()
        crd = resource.to_spec(protocols=crd_protocols)

        assert resource.get_spec_diff(crd, owner_namespace="default") == {
            "protocols": Diff(
                remote=resource.protocols.model_dump(), local=crd_protocols
            )
        }

    def test_is_matching_case_protocols(self):
        resource = NetworkResource(
            **{  # noqa: PIE804
                "id": "UmVzb3VyY2U6MTI3NTIxMw==",
                "name": "My K8S Resource",
                "createdAt": "2024-02-15T01:13:51.059028+00:00",
                "updatedAt": "2024-02-15T01:20:24.242272+00:00",
                "address": {"type": "DNS", "value": "my.default.cluster.local"},
                "alias": "mine.local",
                "isVisible": True,
                "isBrowserShortcutEnabled": False,
                "remoteNetwork": {"id": "UmVtb3RlTmV0d29yazo5Njc0OTU="},
                "securityPolicy": None,
                "protocols": {
                    "allowIcmp": True,
                    "tcp": {"policy": "ALLOW_ALL", "ports": []},
                    "udp": {"policy": "ALLOW_ALL", "ports": []},
                },
                "tags": [
                    {"key": "env", "value": "dev"},
                ],
            }
        )

        crd = ResourceSpec(
            **{  # noqa: PIE804
                "address": "my.default.cluster.local",
                "alias": "mine.local",
                "id": "UmVzb3VyY2U6MTI3NTIxMw==",
                "isBrowserShortcutEnabled": False,
                "isVisible": True,
                "name": "My K8S Resource",
                "remoteNetworkId": "UmVtb3RlTmV0d29yazo5Njc0OTU=",
                "tags": [
                    {"key": "env", "value": "dev"},
                ],
            }
        )

        assert resource.get_spec_diff(crd, owner_namespace="default") == {}


class TestKubernetesResourceModel:
    def test_get_spec_diff_when_in_sync(self, kubernetes_resource_factory):
        resource = kubernetes_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(gateway_ref={"name": "my-gateway"})

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id",
            return_value="gw-1",
        ) as resolve_mock:
            assert resource.get_spec_diff(crd, owner_namespace="default") == {}

        resolve_mock.assert_called_once_with(
            "twingategateways", "default", "my-gateway"
        )

    def test_get_spec_diff_for_gateway_drift(self, kubernetes_resource_factory):
        resource = kubernetes_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(gateway_ref={"name": "my-gateway"})

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id",
            return_value="gw-2",
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {
                "gateway_id": Diff(remote="gw-1", local="gw-2"),
            }


class TestWebAppResourceModel:
    def test_get_spec_diff_when_no_diff(self, web_app_resource_factory):
        resource = web_app_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(gateway_ref={"name": "my-gateway"})

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {}

    def test_get_spec_diff_for_gateway_drift(self, web_app_resource_factory):
        resource = web_app_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(gateway_ref={"name": "my-gateway"})

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-2"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {
                "gateway_id": Diff(remote="gw-1", local="gw-2"),
            }

    def test_get_spec_diff_for_port_drift(self, web_app_resource_factory):
        resource = web_app_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(
            gateway_ref={"name": "my-gateway"},
            downstream={"port": 8443},
            upstream={"port": 9090},
        )

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {
                "downstream": Diff(
                    remote={"port": resource.downstream.port, "tls_mode": "NONE"},
                    local={"port": 8443, "tls_mode": "NONE"},
                ),
                "upstream": Diff(
                    remote={"port": resource.upstream.port, "tls_mode": "NONE"},
                    local={"port": 9090, "tls_mode": "NONE"},
                ),
            }

    def test_get_spec_diff_for_tls_mode_drift(self, web_app_resource_factory):
        resource = web_app_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(
            gateway_ref={"name": "my-gateway"},
            downstream={"port": resource.downstream.port, "tls_mode": "TLS13"},
            upstream={"port": resource.upstream.port, "tls_mode": "VERIFY_FULL"},
        )

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {
                "downstream": Diff(
                    remote={"port": resource.downstream.port, "tls_mode": "NONE"},
                    local={"port": resource.downstream.port, "tls_mode": "TLS13"},
                ),
                "upstream": Diff(
                    remote={"port": resource.upstream.port, "tls_mode": "NONE"},
                    local={"port": resource.upstream.port, "tls_mode": "VERIFY_FULL"},
                ),
            }

    def test_get_spec_diff_ignores_header_rewrite_ordering(
        self, web_app_resource_factory
    ):
        resource = web_app_resource_factory(
            gateway=ResourceGateway(id="gw-1"),
            request_header_rewrites=[
                RequestHeaderRewrite(name="X-A", value="1"),
                RequestHeaderRewrite(name="X-B", value="2"),
            ],
        )
        crd = resource.to_spec(
            gateway_ref={"name": "my-gateway"},
            request_header_rewrites=[
                {"name": "X-B", "value": "2"},
                {"name": "X-A", "value": "1"},
            ],
        )

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {}

    def test_get_spec_diff_for_header_rewrite_drift(self, web_app_resource_factory):
        resource = web_app_resource_factory(
            gateway=ResourceGateway(id="gw-1"),
            request_header_rewrites=[RequestHeaderRewrite(name="X-A", value="1")],
        )
        crd = resource.to_spec(
            gateway_ref={"name": "my-gateway"},
            request_header_rewrites=[{"name": "X-A", "value": "2"}],
        )

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {
                "request_header_rewrites": Diff(
                    remote={"X-A": "1"}, local={"X-A": "2"}
                ),
            }


class TestPostgreSQLResourceModel:
    @pytest.mark.parametrize(
        ("remote_auth", "crd_auth"),
        [
            (
                {
                    "__typename": "PostgreSQLPasswordAuth",
                    "user": "viewer",
                    "credential": "prod-viewer",
                },
                PostgreSQLAuth(
                    password=PostgreSQLPasswordAuth(
                        user="viewer", credential="prod-viewer"
                    )
                ),
            ),
            (
                {
                    "__typename": "PostgreSQLAWSIAMAuth",
                    "user": "viewer",
                    "region": "us-east-1",
                    "assumeRoleArn": None,
                },
                PostgreSQLAuth(
                    aws_iam=PostgreSQLAWSIAMAuth(user="viewer", region="us-east-1")
                ),
            ),
            (
                {
                    "__typename": "PostgreSQLGCPIAMAuth",
                    "impersonateServiceAccount": "viewer@proj.iam.gserviceaccount.com",
                    "instanceId": "orders-db",
                    "projectId": None,
                },
                PostgreSQLAuth(
                    gcp_iam=PostgreSQLGCPIAMAuth(
                        impersonate_service_account="viewer@proj.iam.gserviceaccount.com",
                        instance_id="orders-db",
                    )
                ),
            ),
            (
                {
                    "__typename": "PostgreSQLGCPIAMAuth",
                    "impersonateServiceAccount": "viewer@proj.iam.gserviceaccount.com",
                    "instanceId": "orders-db",
                    "projectId": "my-project",
                },
                PostgreSQLAuth(
                    gcp_iam=PostgreSQLGCPIAMAuth(
                        impersonate_service_account="viewer@proj.iam.gserviceaccount.com",
                        instance_id="orders-db",
                        project_id="my-project",
                    )
                ),
            ),
        ],
    )
    def test_auths_are_parsed_by_typename(
        self, postgre_sql_resource_factory, remote_auth, crd_auth
    ):
        resource = postgre_sql_resource_factory(auths=[remote_auth])

        assert resource.auths == [crd_auth]

    def test_unknown_auth_typename_is_rejected(self, postgre_sql_resource_factory):
        with pytest.raises(ValidationError, match="PostgreSQLKerberosAuth"):
            postgre_sql_resource_factory(
                auths=[{"__typename": "PostgreSQLKerberosAuth", "user": "viewer"}]
            )

    def test_get_spec_diff_when_no_diff(self, postgre_sql_resource_factory):
        resource = postgre_sql_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(gateway_ref={"name": "my-gateway"})

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {}

    def test_get_spec_diff_for_gateway_drift(self, postgre_sql_resource_factory):
        resource = postgre_sql_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(gateway_ref={"name": "my-gateway"})

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-2"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {
                "gateway_id": Diff(remote="gw-1", local="gw-2"),
            }

    def test_get_spec_diff_for_port_and_tls_mode_drift(
        self, postgre_sql_resource_factory
    ):
        resource = postgre_sql_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(
            gateway_ref={"name": "my-gateway"},
            downstream={"port": 6432},
            upstream={"port": 5433, "tls_mode": "VERIFY_CA"},
        )

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {
                "downstream": Diff(remote={"port": 5432}, local={"port": 6432}),
                "upstream": Diff(
                    remote={"port": 5432, "tls_mode": "VERIFY_FULL"},
                    local={"port": 5433, "tls_mode": "VERIFY_CA"},
                ),
            }

    def test_get_spec_diff_ignores_downstream_tls_mode(
        self, postgre_sql_resource_factory
    ):
        resource = postgre_sql_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(
            gateway_ref={"name": "my-gateway"},
            downstream={"port": 5432, "tls_mode": "TLS13"},
        )

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {}

    def test_get_spec_diff_for_database_drift(self, postgre_sql_resource_factory):
        resource = postgre_sql_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(
            gateway_ref={"name": "my-gateway"},
            postgresql={"database": "orders", "auths": resource.auths},
        )

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {
                "database": Diff(remote="postgres", local="orders"),
            }

    def test_get_spec_diff_reverts_omitted_database_to_postgres(
        self, postgre_sql_resource_factory
    ):
        resource = postgre_sql_resource_factory(
            gateway=ResourceGateway(id="gw-1"), database="orders"
        )
        crd = resource.to_spec(
            gateway_ref={"name": "my-gateway"}, postgresql={"auths": resource.auths}
        )

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {
                "database": Diff(remote="orders", local="postgres"),
            }

    def test_get_spec_diff_for_auths_drift(self, postgre_sql_resource_factory):
        resource = postgre_sql_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(
            gateway_ref={"name": "my-gateway"},
            postgresql={
                "auths": [{"awsIam": {"user": "viewer", "region": "us-east-1"}}]
            },
        )

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {
                "auths": Diff(
                    remote=[auth.model_dump() for auth in resource.auths],
                    local=[
                        PostgreSQLAuth(
                            aws_iam={"user": "viewer", "region": "us-east-1"}
                        ).model_dump()
                    ],
                ),
            }

    @pytest.mark.parametrize(
        ("remote_auth", "crd_auth"),
        [
            (
                {
                    "__typename": "PostgreSQLAWSIAMAuth",
                    "user": "viewer",
                    "region": "us-east-1",
                    "assumeRoleArn": None,
                },
                {"awsIam": {"user": "viewer", "region": "us-east-1"}},
            ),
            (
                {
                    "__typename": "PostgreSQLGCPIAMAuth",
                    "impersonateServiceAccount": "viewer@proj.iam.gserviceaccount.com",
                    "instanceId": "orders-db",
                    "projectId": None,
                },
                {
                    "gcpIam": {
                        "impersonateServiceAccount": "Viewer@Proj.iam.gserviceaccount.com",
                        "instanceId": "orders-db",
                    }
                },
            ),
            (
                {
                    "__typename": "PostgreSQLGCPIAMAuth",
                    "impersonateServiceAccount": "viewer@proj.iam.gserviceaccount.com",
                    "instanceId": "orders-db",
                    "projectId": "my-project",
                },
                {
                    "gcpIam": {
                        "impersonateServiceAccount": "viewer@proj.iam.gserviceaccount.com",
                        "instanceId": "orders-db",
                        "projectId": "my-project",
                    }
                },
            ),
        ],
    )
    def test_get_spec_diff_when_no_diff_for_iam_auths(
        self, postgre_sql_resource_factory, remote_auth, crd_auth
    ):
        resource = postgre_sql_resource_factory(
            gateway=ResourceGateway(id="gw-1"), auths=[remote_auth]
        )
        crd = resource.to_spec(
            gateway_ref={"name": "my-gateway"}, postgresql={"auths": [crd_auth]}
        )

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {}

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("impersonate_service_account", "editor@proj.iam.gserviceaccount.com"),
            ("instance_id", "billing-db"),
            ("project_id", "other-project"),
            ("project_id", None),
        ],
    )
    def test_get_spec_diff_for_gcp_iam_auth_drift(
        self, postgre_sql_resource_factory, field, value
    ):
        remote_auth = {
            "__typename": "PostgreSQLGCPIAMAuth",
            "impersonateServiceAccount": "viewer@proj.iam.gserviceaccount.com",
            "instanceId": "orders-db",
            "projectId": "my-project",
        }
        resource = postgre_sql_resource_factory(
            gateway=ResourceGateway(id="gw-1"), auths=[remote_auth]
        )
        crd_auth = PostgreSQLAuth(
            gcp_iam=resource.auths[0].gcp_iam.model_copy(update={field: value})
        )
        crd = resource.to_spec(
            gateway_ref={"name": "my-gateway"}, postgresql={"auths": [crd_auth]}
        )

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {
                "auths": Diff(
                    remote=[auth.model_dump() for auth in resource.auths],
                    local=[crd_auth.model_dump()],
                ),
            }

    @pytest.mark.parametrize(
        "auth",
        [
            {
                "__typename": "PostgreSQLAWSIAMAuth",
                "user": "viewer",
                "region": "us-east-1",
                "assumeRoleArn": None,
            },
            {
                "__typename": "PostgreSQLGCPIAMAuth",
                "impersonateServiceAccount": "viewer@proj.iam.gserviceaccount.com",
                "instanceId": "orders-db",
                "projectId": None,
            },
        ],
    )
    def test_get_spec_diff_ignores_upstream_tls_mode_for_iam_auths(
        self, postgre_sql_resource_factory, auth
    ):
        resource = postgre_sql_resource_factory(
            gateway=ResourceGateway(id="gw-1"),
            upstream__tls_mode="VERIFY_FULL",
            auths=[auth],
        )
        crd = resource.to_spec(
            gateway_ref={"name": "my-gateway"},
            upstream={"port": 5432, "tls_mode": "NONE"},
        )

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {}

    def test_get_spec_diff_for_upstream_port_drift_for_iam_auths(
        self, postgre_sql_resource_factory
    ):
        resource = postgre_sql_resource_factory(
            gateway=ResourceGateway(id="gw-1"),
            auths=[
                {
                    "__typename": "PostgreSQLAWSIAMAuth",
                    "user": "viewer",
                    "region": "us-east-1",
                    "assumeRoleArn": None,
                }
            ],
        )
        crd = resource.to_spec(
            gateway_ref={"name": "my-gateway"},
            upstream={"port": 5433, "tls_mode": "NONE"},
        )

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {
                "upstream": Diff(remote={"port": 5432}, local={"port": 5433}),
            }

    def test_get_spec_diff_for_upstream_tls_mode_drift_for_password_and_iam_auths(
        self, postgre_sql_resource_factory
    ):
        resource = postgre_sql_resource_factory(
            gateway=ResourceGateway(id="gw-1"),
            auths=[
                {
                    "__typename": "PostgreSQLPasswordAuth",
                    "user": "viewer",
                    "credential": "prod-viewer",
                },
                {
                    "__typename": "PostgreSQLAWSIAMAuth",
                    "user": "viewer",
                    "region": "us-east-1",
                    "assumeRoleArn": None,
                },
            ],
        )
        crd = resource.to_spec(
            gateway_ref={"name": "my-gateway"},
            upstream={"port": 5432, "tls_mode": "NONE"},
        )

        with patch(
            "app.api.client_resources.resolve_ref_to_twingate_id", return_value="gw-1"
        ):
            assert resource.get_spec_diff(crd, owner_namespace="default") == {
                "upstream": Diff(
                    remote={"port": 5432, "tls_mode": "VERIFY_FULL"},
                    local={"port": 5432, "tls_mode": "NONE"},
                ),
            }


class TestResourceFactory:
    def test_name_is_used_for_address(self, base_resource_factory):
        r = base_resource_factory()
        assert r.name in r.address.value


class TestTwingateResourceAPIs:
    def test_get_network_resource_with_valid_id_succeeds(
        self, test_url, api_client, network_resource_factory, mocked_responses
    ):
        resource = network_resource_factory(
            protocols=ResourceProtocols(
                tcp=ResourceProtocol(
                    policy=ProtocolPolicy.RESTRICTED,
                    ports=[{"start": 443, "end": 443}],
                )
            )
        )

        success_response = json.dumps(
            {
                "data": {
                    "resource": resource.model_dump()
                    | {"__typename": "NetworkResource"}
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {"variables": {"id": resource.id}}, strict_match=False
                )
            ],
        )
        result = api_client.get_resource(resource.id)
        assert result == resource

        request_query = json.loads(mocked_responses.calls[0].request.body)["query"]
        assert "protocols" in request_query

    def test_get_kubernetes_resource(
        self, test_url, api_client, kubernetes_resource_factory, mocked_responses
    ):
        resource = kubernetes_resource_factory()

        success_response = json.dumps(
            {
                "data": {
                    "resource": resource.model_dump()
                    | {"__typename": "KubernetesResource"}
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {"variables": {"id": resource.id}}, strict_match=False
                )
            ],
        )
        result = api_client.get_resource(resource.id)
        assert result == resource

    def test_get_invalid_resource(
        self, test_url, api_client, kubernetes_resource_factory, mocked_responses
    ):
        resource = kubernetes_resource_factory()

        success_response = json.dumps(
            {
                "data": {
                    "resource": resource.model_dump()
                    | {"__typename": "InvalidResource"}
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {"variables": {"id": resource.id}}, strict_match=False
                )
            ],
        )
        with pytest.raises(ValueError, match=r"Invalid Resource Type: InvalidResource"):
            api_client.get_resource(resource.id)

    def test_get_resource_with_invalid_b64_id_raises(
        self, test_url, api_client, network_resource_factory, mocked_responses
    ):
        resource = network_resource_factory()

        failed_response = """
        {
          "errors": [
            {
              "message": "{'id': ['Unable to parse global ID']}",
              "locations": [{"line": 2, "column": 3}],
              "path": ["resource"]
            }
          ],
          "data": {
            "resource": null
          }
        }
        """

        mocked_responses.post(test_url, status=200, body=failed_response)
        with pytest.raises(TransportQueryError):
            api_client.get_resource(resource.id)

    def test_resource_create_with_network_type(self, api_client):
        api_client.network_resource_create = MagicMock()
        api_client.kubernetes_resource_create = MagicMock()

        api_client.resource_create(resource_type=ResourceType.NETWORK, mock_argument=1)

        api_client.network_resource_create.assert_called_once_with(mock_argument=1)
        api_client.kubernetes_resource_create.assert_not_called()

    def test_resource_create_with_kubernetes_type(self, api_client):
        api_client.network_resource_create = MagicMock()
        api_client.kubernetes_resource_create = MagicMock()

        api_client.resource_create(
            resource_type=ResourceType.KUBERNETES, mock_argument=1
        )

        api_client.kubernetes_resource_create.assert_called_once_with(mock_argument=1)
        api_client.network_resource_create.assert_not_called()

    def test_resource_create_with_web_app_type(self, api_client):
        api_client.network_resource_create = MagicMock()
        api_client.web_app_resource_create = MagicMock()

        api_client.resource_create(resource_type=ResourceType.WEB_APP, mock_argument=1)

        api_client.web_app_resource_create.assert_called_once_with(mock_argument=1)
        api_client.network_resource_create.assert_not_called()

    def test_resource_update_with_web_app_type(self, api_client):
        api_client.network_resource_update = MagicMock()
        api_client.web_app_resource_update = MagicMock()

        api_client.resource_update(
            id="1", resource_type=ResourceType.WEB_APP, mock_argument=1
        )

        api_client.web_app_resource_update.assert_called_once_with(
            id="1", mock_argument=1
        )
        api_client.network_resource_update.assert_not_called()

    def test_resource_create_with_postgresql_type(self, api_client):
        api_client.network_resource_create = MagicMock()
        api_client.postgresql_resource_create = MagicMock()

        api_client.resource_create(
            resource_type=ResourceType.POSTGRESQL, mock_argument=1
        )

        api_client.postgresql_resource_create.assert_called_once_with(mock_argument=1)
        api_client.network_resource_create.assert_not_called()

    def test_resource_update_with_postgresql_type(self, api_client):
        api_client.network_resource_update = MagicMock()
        api_client.postgresql_resource_update = MagicMock()

        api_client.resource_update(
            id="1", resource_type=ResourceType.POSTGRESQL, mock_argument=1
        )

        api_client.postgresql_resource_update.assert_called_once_with(
            id="1", mock_argument=1
        )
        api_client.network_resource_update.assert_not_called()

    def test_resource_create_failure(
        self, test_url, api_client, network_resource_factory, mocked_responses
    ):
        resource = network_resource_factory()
        crd = resource.to_spec(id=None)
        success_response = json.dumps(
            {"data": {"resourceCreate": {"ok": False, "error": "some error"}}}
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {
                        "variables": crd.model_dump(
                            exclude=[
                                "id",
                                "sync_labels",
                                "type",
                                "gateway_ref",
                                "downstream",
                                "upstream",
                                "request_header_rewrites",
                                "postgresql",
                            ],
                            by_alias=True,
                        )
                    },
                    strict_match=False,
                )
            ],
        )
        with pytest.raises(
            GraphQLMutationError, match=r"resourceCreate mutation failed."
        ):
            api_client.resource_create(
                resource_type=ResourceType.NETWORK,
                **crd.to_graphql_arguments(
                    labels=resource.to_metadata_labels(),
                    owner_namespace="default",
                    exclude={"id"},
                ),
            )

    def test_network_resource_create(
        self, test_url, api_client, network_resource_factory, mocked_responses
    ):
        resource = network_resource_factory()
        crd = resource.to_spec(id=None)
        success_response = json.dumps(
            {
                "data": {
                    "resourceCreate": {
                        "ok": True,
                        "entity": resource.model_dump(by_alias=True),
                    }
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {
                        "variables": crd.model_dump(
                            exclude=[
                                "id",
                                "sync_labels",
                                "type",
                                "gateway_ref",
                                "downstream",
                                "upstream",
                                "request_header_rewrites",
                                "postgresql",
                            ],
                            by_alias=True,
                        )
                        | {"tags": [tag.model_dump() for tag in resource.tags]}
                    },
                    strict_match=False,
                )
            ],
        )
        result = api_client.network_resource_create(
            **crd.to_graphql_arguments(
                labels=resource.to_metadata_labels(),
                owner_namespace="default",
                exclude={"id"},
            ),
        )
        assert result == resource

    def test_kubernetes_resource_create(
        self, test_url, api_client, kubernetes_resource_factory, mocked_responses
    ):
        resource = kubernetes_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(id=None, gateway_ref={"name": "my-gateway"})
        success_response = json.dumps(
            {
                "data": {
                    "kubernetesResourceCreate": {
                        "ok": True,
                        "entity": resource.model_dump(by_alias=True),
                    }
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {"variables": {"gatewayId": "gw-1"}},
                    strict_match=False,
                )
            ],
        )
        with patch(
            "app.crds.resolve_ref_to_twingate_id", return_value="gw-1"
        ) as resolve_mock:
            result = api_client.kubernetes_resource_create(
                **crd.to_graphql_arguments(
                    labels=resource.to_metadata_labels(),
                    owner_namespace="default",
                    exclude={"id"},
                )
            )

        resolve_mock.assert_called_once_with(
            "twingategateways", "default", "my-gateway"
        )
        assert result == resource

    def test_resource_update_with_network_type(self, api_client):
        api_client.network_resource_update = MagicMock()
        api_client.kubernetes_resource_update = MagicMock()

        api_client.resource_update(
            id="1", resource_type=ResourceType.NETWORK, mock_argument=1
        )

        api_client.network_resource_update.assert_called_once_with(
            id="1", mock_argument=1
        )
        api_client.kubernetes_resource_update.assert_not_called()

    def test_resource_update_with_kubernetes_type(self, api_client):
        api_client.network_resource_update = MagicMock()
        api_client.kubernetes_resource_update = MagicMock()

        api_client.resource_update(
            id="1", resource_type=ResourceType.KUBERNETES, mock_argument=1
        )

        api_client.kubernetes_resource_update.assert_called_once_with(
            id="1", mock_argument=1
        )
        api_client.network_resource_update.assert_not_called()

    def test_network_resource_update(
        self, test_url, api_client, network_resource_factory, mocked_responses
    ):
        resource = network_resource_factory()
        crd = resource.to_spec()
        success_response = json.dumps(
            {
                "data": {
                    "resourceUpdate": {
                        "ok": True,
                        "entity": resource.model_dump(by_alias=True),
                    }
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {
                        "variables": crd.model_dump(
                            exclude=[
                                "sync_labels",
                                "type",
                                "gateway_ref",
                                "downstream",
                                "upstream",
                                "request_header_rewrites",
                                "postgresql",
                            ],
                            by_alias=True,
                        )
                        | {"tags": [tag.model_dump() for tag in resource.tags]}
                    },
                    strict_match=False,
                )
            ],
        )
        result = api_client.network_resource_update(
            **crd.to_graphql_arguments(
                labels=resource.to_metadata_labels(), owner_namespace="default"
            )
        )
        assert result == resource

    def test_kubernetes_resource_update(
        self, test_url, api_client, kubernetes_resource_factory, mocked_responses
    ):
        resource = kubernetes_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(gateway_ref={"name": "my-gateway"})

        success_response = json.dumps(
            {
                "data": {
                    "kubernetesResourceUpdate": {
                        "ok": True,
                        "entity": resource.model_dump(by_alias=True),
                    }
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {"variables": {"gatewayId": "gw-1"}},
                    strict_match=False,
                )
            ],
        )

        with patch(
            "app.crds.resolve_ref_to_twingate_id", return_value="gw-1"
        ) as resolve_mock:
            result = api_client.kubernetes_resource_update(
                **crd.to_graphql_arguments(
                    labels=resource.to_metadata_labels(), owner_namespace="default"
                )
            )

        resolve_mock.assert_called_once_with(
            "twingategateways", "default", "my-gateway"
        )
        assert result == resource

    def test_get_web_app_resource(
        self, test_url, api_client, web_app_resource_factory, mocked_responses
    ):
        resource = web_app_resource_factory(gateway=ResourceGateway(id="gw-1"))

        success_response = json.dumps(
            {
                "data": {
                    "resource": resource.model_dump(by_alias=True)
                    | {"__typename": "WebAppResource"}
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {"variables": {"id": resource.id}}, strict_match=False
                )
            ],
        )
        result = api_client.get_resource(resource.id)
        assert result == resource

    def test_web_app_resource_create(
        self, test_url, api_client, web_app_resource_factory, mocked_responses
    ):
        resource = web_app_resource_factory(
            gateway=ResourceGateway(id="gw-1"),
            downstream__tls_mode="TLS13",
            upstream__tls_mode="VERIFY_FULL",
        )
        crd = resource.to_spec(
            id=None,
            gateway_ref={"name": "my-gateway"},
        )
        success_response = json.dumps(
            {
                "data": {
                    "webAppResourceCreate": {
                        "ok": True,
                        "entity": resource.model_dump(by_alias=True),
                    }
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {
                        "variables": {
                            "gatewayId": "gw-1",
                            "downstream": {
                                "port": resource.downstream.port,
                                "tlsMode": "TLS13",
                            },
                            "upstream": {
                                "port": resource.upstream.port,
                                "tlsMode": "VERIFY_FULL",
                            },
                        }
                    },
                    strict_match=False,
                )
            ],
        )
        with patch(
            "app.crds.resolve_ref_to_twingate_id", return_value="gw-1"
        ) as resolve_mock:
            result = api_client.web_app_resource_create(
                **crd.to_graphql_arguments(
                    labels=resource.to_metadata_labels(),
                    owner_namespace="default",
                    exclude={"id"},
                )
            )

        resolve_mock.assert_called_once_with(
            "twingategateways", "default", "my-gateway"
        )
        assert result == resource

    def test_web_app_resource_update(
        self, test_url, api_client, web_app_resource_factory, mocked_responses
    ):
        resource = web_app_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(gateway_ref={"name": "my-gateway"})
        success_response = json.dumps(
            {
                "data": {
                    "webAppResourceUpdate": {
                        "ok": True,
                        "entity": resource.model_dump(by_alias=True),
                    }
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {"variables": {"gatewayId": "gw-1"}},
                    strict_match=False,
                )
            ],
        )
        with patch("app.crds.resolve_ref_to_twingate_id", return_value="gw-1"):
            result = api_client.web_app_resource_update(
                **crd.to_graphql_arguments(
                    labels=resource.to_metadata_labels(), owner_namespace="default"
                )
            )

        assert result == resource

    def test_web_app_resource_update_clears_removed_alias(
        self, test_url, api_client, web_app_resource_factory, mocked_responses
    ):
        resource = web_app_resource_factory(
            alias="app.internal", gateway=ResourceGateway(id="gw-1")
        )
        crd = resource.to_spec(gateway_ref={"name": "my-gateway"}).model_copy(
            update={"alias": None}
        )
        updated_resource = resource.model_copy(update={"alias": None})
        success_response = json.dumps(
            {
                "data": {
                    "webAppResourceUpdate": {
                        "ok": True,
                        "entity": updated_resource.model_dump(by_alias=True),
                    }
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {"variables": {"alias": None}},
                    strict_match=False,
                )
            ],
        )
        with patch("app.crds.resolve_ref_to_twingate_id", return_value="gw-1"):
            result = api_client.web_app_resource_update(
                **crd.to_graphql_arguments(
                    labels=resource.to_metadata_labels(), owner_namespace="default"
                )
            )

        assert result == updated_resource

    def test_get_postgresql_resource(
        self, test_url, api_client, postgre_sql_resource_factory, mocked_responses
    ):
        resource = postgre_sql_resource_factory(gateway=ResourceGateway(id="gw-1"))

        success_response = json.dumps(
            {
                "data": {
                    "resource": postgresql_resource_response(resource)
                    | {"__typename": "PostgreSQLResource"}
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {"variables": {"id": resource.id}}, strict_match=False
                )
            ],
        )
        result = api_client.get_resource(resource.id)
        assert result == resource

    def test_postgresql_resource_create(
        self, test_url, api_client, postgre_sql_resource_factory, mocked_responses
    ):
        resource = postgre_sql_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(
            id=None,
            gateway_ref={"name": "my-gateway"},
        )
        success_response = json.dumps(
            {
                "data": {
                    "postgresqlResourceCreate": {
                        "ok": True,
                        "entity": postgresql_resource_response(resource),
                    }
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {
                        "variables": {
                            "gatewayId": "gw-1",
                            "downstream": {"port": 5432},
                            "upstream": {"port": 5432, "tlsMode": "VERIFY_FULL"},
                            "database": "postgres",
                            "auths": [
                                {
                                    "password": {
                                        "user": "viewer",
                                        "credential": "prod-viewer",
                                    }
                                }
                            ],
                        }
                    },
                    strict_match=False,
                )
            ],
        )
        with patch(
            "app.crds.resolve_ref_to_twingate_id", return_value="gw-1"
        ) as resolve_mock:
            result = api_client.postgresql_resource_create(
                **crd.to_graphql_arguments(
                    labels=resource.to_metadata_labels(),
                    owner_namespace="default",
                    exclude={"id"},
                )
            )

        resolve_mock.assert_called_once_with(
            "twingategateways", "default", "my-gateway"
        )
        assert result == resource

    def test_postgresql_resource_create_sends_default_database(
        self, test_url, api_client, postgre_sql_resource_factory, mocked_responses
    ):
        resource = postgre_sql_resource_factory(
            gateway=ResourceGateway(id="gw-1"), database="orders"
        )
        crd = resource.to_spec(
            id=None,
            gateway_ref={"name": "my-gateway"},
            postgresql={"auths": resource.auths},
        )
        mocked_responses.post(
            test_url,
            status=200,
            body=json.dumps(
                {
                    "data": {
                        "postgresqlResourceCreate": {
                            "ok": True,
                            "entity": postgresql_resource_response(resource),
                        }
                    }
                }
            ),
        )

        with patch("app.crds.resolve_ref_to_twingate_id", return_value="gw-1"):
            api_client.postgresql_resource_create(
                **crd.to_graphql_arguments(
                    labels=resource.to_metadata_labels(),
                    owner_namespace="default",
                    exclude={"id"},
                )
            )

        variables = json.loads(mocked_responses.calls[0].request.body)["variables"]
        assert variables["database"] == "postgres"

    def test_postgresql_resource_update(
        self, test_url, api_client, postgre_sql_resource_factory, mocked_responses
    ):
        resource = postgre_sql_resource_factory(gateway=ResourceGateway(id="gw-1"))
        crd = resource.to_spec(gateway_ref={"name": "my-gateway"})
        success_response = json.dumps(
            {
                "data": {
                    "postgresqlResourceUpdate": {
                        "ok": True,
                        "entity": postgresql_resource_response(resource),
                    }
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {"variables": {"gatewayId": "gw-1", "database": "postgres"}},
                    strict_match=False,
                )
            ],
        )
        with patch("app.crds.resolve_ref_to_twingate_id", return_value="gw-1"):
            result = api_client.postgresql_resource_update(
                **crd.to_graphql_arguments(
                    labels=resource.to_metadata_labels(), owner_namespace="default"
                )
            )

        assert result == resource

    def test_resource_delete(self, test_url, api_client, mocked_responses):
        success_response = json.dumps({"data": {"resourceDelete": {"ok": True}}})

        mocked_responses.post(
            test_url,
            status=200,
            body=success_response,
            match=[
                responses.matchers.json_params_matcher(
                    {"variables": {"id": "some-id"}}, strict_match=False
                )
            ],
        )
        result = api_client.resource_delete("some-id")
        assert result is True

    def test_resource_delete_with_invalid_id_returns_false(
        self, test_url, api_client, mocked_responses
    ):
        failed_response = """
            {
              "errors": [
                {
                  "message": "{'id': ['Unable to parse global ID']}",
                  "locations": [{"line": 2, "column": 3}],
                  "path": ["connector"]
                }
              ],
              "data": {
                "resourceDelete": null
              }
            }
        """

        mocked_responses.post(
            test_url,
            status=200,
            body=failed_response,
            match=[
                responses.matchers.json_params_matcher(
                    {"variables": {"id": "some-id"}}, strict_match=False
                )
            ],
        )
        result = api_client.resource_delete("some-id")
        assert result is False

    def test_resource_delete_with_id_already_deleted_returns_true(
        self, test_url, api_client, mocked_responses
    ):
        failed_response = json.dumps(
            {
                "data": {
                    "resourceDelete": {
                        "ok": False,
                        "error": "Resource with id 'some-id' does not exist",
                    }
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=failed_response,
            match=[
                responses.matchers.json_params_matcher(
                    {"variables": {"id": "some-id"}}, strict_match=False
                )
            ],
        )
        result = api_client.resource_delete("some-id")
        assert result is True

    def test_resource_delete_raises_if_unknown_error(
        self, test_url, api_client, mocked_responses
    ):
        failed_response = json.dumps(
            {
                "data": {
                    "resourceDelete": {
                        "ok": False,
                        "error": "Something unknown happened...",
                    }
                }
            }
        )

        mocked_responses.post(
            test_url,
            status=200,
            body=failed_response,
            match=[
                responses.matchers.json_params_matcher(
                    {"variables": {"id": "some-id"}}, strict_match=False
                )
            ],
        )
        with pytest.raises(
            GraphQLMutationError, match=r"resourceDelete mutation failed."
        ):
            api_client.resource_delete("some-id")
