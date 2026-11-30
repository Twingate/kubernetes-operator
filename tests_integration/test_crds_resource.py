import subprocess

import orjson as json
import pytest

from tests_integration.utils import (
    kubectl_apply,
    kubectl_create,
    kubectl_delete,
    kubectl_get,
)


def postgresql_resource_object(name: str, **spec_overrides) -> str:
    spec = {
        "name": "My PostgreSQL Resource",
        "address": "postgresql.default.svc.cluster.local",
        "type": "PostgreSQL",
        "gatewayRef": {"name": "my-gateway"},
        "downstream": {"port": 5432},
        "upstream": {"port": 5432, "tlsMode": "VERIFY_FULL"},
        "postgresql": {
            "auths": [{"password": {"user": "viewer", "credential": "prod-viewer"}}]
        },
    } | spec_overrides
    return json.dumps(
        {
            "apiVersion": "twingate.com/v1beta",
            "kind": "TwingateResource",
            "metadata": {"name": name},
            "spec": {key: value for key, value in spec.items() if value is not None},
        }
    ).decode()


def test_spec_is_required(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
                name: {unique_resource_name}
        """
        )

    stderr = ex.value.stderr.decode()
    assert "spec: Required value" in stderr


@pytest.mark.parametrize(
    "alias_line", ["alias: app.internal", "alias: null", "# no alias"]
)
def test_alias_accepted(unique_resource_name, alias_line):
    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
            name: {unique_resource_name}
        spec:
            name: My K8S Resource
            address: my.default.cluster.local
            {alias_line}
    """
    )

    assert result.returncode == 0
    kubectl_delete("tgr", unique_resource_name)


def test_alias_cant_be_empty(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
                name: {unique_resource_name}
            spec:
                name: My K8S Resource
                address: my.default.cluster.local
                alias: ""
        """
        )

    stderr = ex.value.stderr.decode()
    assert "spec.alias in body should be at least 1 chars long" in stderr


def test_browser_shortcut_false_allows_wildcard_address(unique_resource_name):
    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
            name: {unique_resource_name}
        spec:
            name: My K8S Resource
            address: "*.default.cluster.local"
            isBrowserShortcutEnabled: false
    """
    )

    assert result.returncode == 0
    kubectl_delete("tgr", unique_resource_name)


def test_browser_shortcut_cant_have_wildcard_address(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
                name: {unique_resource_name}
            spec:
                name: My K8S Resource
                address: "*.default.cluster.local"
                isBrowserShortcutEnabled: true
        """
        )

    stderr = ex.value.stderr.decode()
    assert (
        "if isBrowserShortcutEnabled is set to true, then address can't be wildcard"
        in stderr
    )

    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
                name: {unique_resource_name}
            spec:
                name: My K8S Resource
                address: "foo?.default.cluster.local"
                isBrowserShortcutEnabled: true
        """
        )

    stderr = ex.value.stderr.decode()
    assert (
        "if isBrowserShortcutEnabled is set to true, then address can't be wildcard"
        in stderr
    )


def test_protocols_tcp_allowall_cant_specify_ports(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
                name: {unique_resource_name}
            spec:
                name: My K8S Resource
                address: "foo.default.cluster.local"
                protocols:
                    tcp:
                        policy: ALLOW_ALL
                        ports:
                            - start: 80
                              end: 80
        """
        )

    stderr = ex.value.stderr.decode()
    assert "Can't specify port ranges for ALLOW_ALL policy." in stderr

    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
            name: {unique_resource_name}
        spec:
            name: My K8S Resource
            address: "*.default.cluster.local"
            protocols:
                tcp:
                    policy: ALLOW_ALL
    """
    )

    assert result.returncode == 0, result.value.stderr.decode()
    kubectl_delete("tgr", unique_resource_name)


def test_protocols_udp_allowall_cant_specify_ports(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
                name: {unique_resource_name}
            spec:
                name: My K8S Resource
                address: "foo.default.cluster.local"
                protocols:
                    udp:
                        policy: ALLOW_ALL
                        ports:
                            - start: 80
                              end: 80
        """
        )

    stderr = ex.value.stderr.decode()
    assert "Can't specify port ranges for ALLOW_ALL policy." in stderr

    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
            name: {unique_resource_name}
        spec:
            name: My K8S Resource
            address: "*.default.cluster.local"
            protocols:
                udp:
                    policy: ALLOW_ALL
    """
    )

    assert result.returncode == 0, result.value.stderr.decode()
    kubectl_delete("tgr", unique_resource_name)


def test_protocols_tcp_restricted(unique_resource_name):
    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
            name: {unique_resource_name}
        spec:
            name: My K8S Resource
            address: "foo.default.cluster.local"
            protocols:
                tcp:
                    policy: RESTRICTED
    """
    )

    assert result.returncode == 0, result.value.stderr.decode()
    kubectl_delete("tgr", unique_resource_name)

    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
            name: {unique_resource_name}
        spec:
            name: My K8S Resource
            address: "foo.default.cluster.local"
            protocols:
                tcp:
                    policy: RESTRICTED
                    ports:
                        - start: 80
                          end: 80
    """
    )

    assert result.returncode == 0, result.value.stderr.decode()
    kubectl_delete("tgr", unique_resource_name)


def test_protocols_udp_restricted(unique_resource_name):
    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
            name: {unique_resource_name}
        spec:
            name: My K8S Resource
            address: "foo.default.cluster.local"
            protocols:
                udp:
                    policy: RESTRICTED
    """
    )

    assert result.returncode == 0, result.value.stderr.decode()
    kubectl_delete("tgr", unique_resource_name)

    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
            name: {unique_resource_name}
        spec:
            name: My K8S Resource
            address: "foo.default.cluster.local"
            protocols:
                udp:
                    policy: RESTRICTED
                    ports:
                        - start: 80
                          end: 80
    """
    )

    assert result.returncode == 0, result.value.stderr.decode()
    kubectl_delete("tgr", unique_resource_name)


def test_protocols_tcp_restricted_port_values_must_be_valid(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
                name: {unique_resource_name}
            spec:
                name: My K8S Resource
                address: "foo.default.cluster.local"
                protocols:
                    tcp:
                        policy: RESTRICTED
                        ports:
                            - start: -1
                              end: 10
        """
        )

    stderr = ex.value.stderr.decode()
    assert "Invalid value: -1" in stderr


def test_protocols_tcp_restricted_port_values_start_must_be_lte_end(
    unique_resource_name,
):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
                name: {unique_resource_name}
            spec:
                name: My K8S Resource
                address: "foo.default.cluster.local"
                protocols:
                    tcp:
                        policy: RESTRICTED
                        ports:
                            - start: 8080
                              end: 7080
        """
        )

    stderr = ex.value.stderr.decode()
    assert "Start port value must be less or equal to end port value" in stderr


def test_protocols_udp_restricted_port_values_must_be_valid(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
                name: {unique_resource_name}
            spec:
                name: My K8S Resource
                address: "foo.default.cluster.local"
                protocols:
                    tcp:
                        policy: RESTRICTED
                        ports:
                            - start: 1
                              end: 1000000000
        """
        )

    stderr = ex.value.stderr.decode()
    assert "Invalid value: 1000000000" in stderr, stderr


def test_protocols_udp_restricted_port_values_start_must_be_lte_end(
    unique_resource_name,
):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
                name: {unique_resource_name}
            spec:
                name: My K8S Resource
                address: "foo.default.cluster.local"
                protocols:
                    udp:
                        policy: RESTRICTED
                        ports:
                            - start: 8080
                              end: 7080
        """
        )

    stderr = ex.value.stderr.decode()
    assert "Start port value must be less or equal to end port value" in stderr


def test_resource_type_is_immutable(unique_resource_name):
    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
          name: {unique_resource_name}
        spec:
          name: My K8S Resource
          address: "foo.default.cluster.local"
          type: Network
        """
    )
    assert result.returncode == 0

    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_apply(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My K8S Resource
              address: "foo.default.cluster.local"
              type: Kubernetes
              gatewayRef:
                name: my-gateway
            """
        )

    stderr = ex.value.stderr.decode()
    assert "Resource type is immutable" in stderr

    kubectl_delete("tgr", unique_resource_name)


def test_network_resource_cannot_have_gateway_ref(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My K8S Resource
              address: "foo.default.cluster.local"
              type: Network
              gatewayRef:
                name: my-gateway
            """
        )

    stderr = ex.value.stderr.decode()
    assert "Network Resources do not allow it" in stderr


@pytest.mark.parametrize("resource_type", ["Kubernetes", "WebApp", "PostgreSQL"])
def test_non_network_resource_must_have_gateway_ref(
    unique_resource_name, resource_type
):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My Resource
              address: "foo.default.cluster.local"
              type: {resource_type}
            """
        )

    stderr = ex.value.stderr.decode()
    assert "Kubernetes, WebApp and PostgreSQL Resources require gatewayRef" in stderr


def test_kubernetes_resource_with_gateway_ref_accepted(unique_resource_name):
    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
          name: {unique_resource_name}
        spec:
          name: My K8S Resource
          address: "kubernetes.default.svc.cluster.local"
          type: Kubernetes
          gatewayRef:
            name: my-gateway
        """
    )
    assert result.returncode == 0
    kubectl_delete("tgr", unique_resource_name)


def test_kubernetes_resource_with_gateway_ref_name_required(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My K8S Resource
              address: "kubernetes.default.svc.cluster.local"
              type: Kubernetes
              gatewayRef:
                namespace: default
            """
        )

    stderr = ex.value.stderr.decode()
    assert "spec.gatewayRef.name: Required value" in stderr


def test_web_app_resource_with_gateway_ref_accepted(unique_resource_name):
    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
          name: {unique_resource_name}
        spec:
          name: My WebApp Resource
          address: "webapp.default.svc.cluster.local"
          type: WebApp
          gatewayRef:
            name: my-gateway
          downstream:
            port: 80
          upstream:
            port: 8080
        """
    )
    assert result.returncode == 0
    kubectl_delete("tgr", unique_resource_name)


def test_web_app_resource_must_have_downstream_and_upstream(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My WebApp Resource
              address: "webapp.default.svc.cluster.local"
              type: WebApp
              gatewayRef:
                name: my-gateway
            """
        )

    stderr = ex.value.stderr.decode()
    assert "WebApp and PostgreSQL Resources require downstream and upstream" in stderr


def test_network_resource_cannot_have_downstream_and_upstream(
    unique_resource_name,
):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My Network Resource
              address: "network.default.svc.cluster.local"
              downstream:
                port: 80
              upstream:
                port: 8080
            """
        )

    stderr = ex.value.stderr.decode()
    assert "other Resource types allow neither" in stderr


def test_web_app_resource_rejects_out_of_range_port(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My WebApp Resource
              address: "webapp.default.svc.cluster.local"
              type: WebApp
              gatewayRef:
                name: my-gateway
              downstream:
                port: 70000
              upstream:
                port: 8080
            """
        )

    stderr = ex.value.stderr.decode()
    assert "spec.downstream.port" in stderr


def test_web_app_resource_with_tls_mode_accepted(unique_resource_name):
    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
          name: {unique_resource_name}
        spec:
          name: My WebApp Resource
          address: "webapp.default.svc.cluster.local"
          type: WebApp
          gatewayRef:
            name: my-gateway
          downstream:
            port: 443
            tlsMode: TLS13
          upstream:
            port: 8443
            tlsMode: VERIFY_FULL
        """
    )
    assert result.returncode == 0
    kubectl_delete("tgr", unique_resource_name)


def test_web_app_resource_rejects_unknown_tls_mode(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My WebApp Resource
              address: "webapp.default.svc.cluster.local"
              type: WebApp
              gatewayRef:
                name: my-gateway
              downstream:
                port: 443
                tlsMode: VERIFY_FULL
              upstream:
                port: 8443
                tlsMode: TLS13
            """
        )

    stderr = ex.value.stderr.decode()
    assert "spec.downstream.tlsMode" in stderr
    assert "spec.upstream.tlsMode" in stderr


def test_web_app_resource_with_request_header_rewrites_accepted(unique_resource_name):
    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
          name: {unique_resource_name}
        spec:
          name: My WebApp Resource
          address: "webapp.default.svc.cluster.local"
          type: WebApp
          gatewayRef:
            name: my-gateway
          downstream:
            port: 80
          upstream:
            port: 8080
          requestHeaderRewrites:
            - name: X-Forwarded-Host
              value: web-app.int
        """
    )
    assert result.returncode == 0
    kubectl_delete("tgr", unique_resource_name)


def test_web_app_resource_request_header_rewrite_requires_name_and_value(
    unique_resource_name,
):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My WebApp Resource
              address: "webapp.default.svc.cluster.local"
              type: WebApp
              gatewayRef:
                name: my-gateway
              downstream:
                port: 80
              upstream:
                port: 8080
              requestHeaderRewrites:
                - name: X-Forwarded-Host
            """
        )

    stderr = ex.value.stderr.decode()
    assert "value" in stderr


def test_web_app_resource_rejects_duplicate_request_header_rewrite_names(
    unique_resource_name,
):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My WebApp Resource
              address: "webapp.default.svc.cluster.local"
              type: WebApp
              gatewayRef:
                name: my-gateway
              downstream:
                port: 80
              upstream:
                port: 8080
              requestHeaderRewrites:
                - name: X-Forwarded-Host
                  value: web-app.int
                - name: X-Forwarded-Host
                  value: other.int
            """
        )

    stderr = ex.value.stderr.decode()
    assert "duplicate" in stderr.lower()


def test_non_web_app_resource_cannot_have_request_header_rewrites(
    unique_resource_name,
):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My Network Resource
              address: "network.default.svc.cluster.local"
              requestHeaderRewrites:
                - name: X-Forwarded-Host
                  value: web-app.int
            """
        )

    stderr = ex.value.stderr.decode()
    assert "requestHeaderRewrites can only be set for WebApp Resources" in stderr


@pytest.mark.parametrize(
    "spec_overrides",
    [
        {},
        {
            "postgresql": {
                "database": "orders",
                "auths": [
                    {"password": {"user": "viewer", "credential": "prod-viewer"}}
                ],
            }
        },
        {"upstream": {"port": 5432}},
        {
            "postgresql": {
                "auths": [{"awsIam": {"user": "viewer", "region": "us-east-1"}}]
            }
        },
        {
            "upstream": {"port": 5432, "tlsMode": "VERIFY_CA"},
            "postgresql": {
                "auths": [
                    {
                        "awsIam": {
                            "user": "viewer",
                            "region": "us-east-1",
                            "assumeRoleArn": "arn:aws:iam::123456789012:role/gateway-db",
                        }
                    }
                ]
            },
        },
        {
            "postgresql": {
                "auths": [
                    {
                        "gcpIam": {
                            "impersonateServiceAccount": (
                                "viewer@proj.iam.gserviceaccount.com"
                            ),
                            "instanceId": "orders-db",
                        }
                    }
                ]
            }
        },
        {
            "postgresql": {
                "auths": [
                    {
                        "gcpIam": {
                            "impersonateServiceAccount": (
                                "viewer@proj.iam.gserviceaccount.com"
                            ),
                            "instanceId": "orders-db",
                            "projectId": "my-project",
                        }
                    }
                ]
            }
        },
        {
            "postgresql": {
                "auths": [
                    {"password": {"user": "viewer", "credential": "prod-viewer"}},
                    {"password": {"user": "editor", "credential": "prod-editor"}},
                ]
            }
        },
        {
            "postgresql": {
                "database": "orders",
                "auths": [
                    {"password": {"user": "viewer", "credential": "prod-viewer"}},
                    {
                        "awsIam": {
                            "user": "viewer",
                            "region": "us-east-1",
                            "assumeRoleArn": "arn:aws:iam::123456789012:role/gateway-db",
                        }
                    },
                    {
                        "gcpIam": {
                            "impersonateServiceAccount": (
                                "viewer@proj.iam.gserviceaccount.com"
                            ),
                            "instanceId": "orders-db",
                        }
                    },
                ],
            }
        },
    ],
)
def test_postgresql_resource_accepted(unique_resource_name, spec_overrides):
    result = kubectl_create(
        postgresql_resource_object(unique_resource_name, **spec_overrides)
    )
    assert result.returncode == 0
    kubectl_delete("tgr", unique_resource_name)


@pytest.mark.parametrize("field", ["downstream", "upstream"])
def test_postgresql_resource_must_have_downstream_and_upstream(
    unique_resource_name, field
):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            postgresql_resource_object(unique_resource_name, **{field: None})
        )

    stderr = ex.value.stderr.decode()
    assert "WebApp and PostgreSQL Resources require downstream and upstream" in stderr


def test_postgresql_resource_must_have_postgresql(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            postgresql_resource_object(unique_resource_name, postgresql=None)
        )

    stderr = ex.value.stderr.decode()
    assert "PostgreSQL Resource requires postgresql" in stderr


def test_postgresql_resource_must_have_auths(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            postgresql_resource_object(
                unique_resource_name, postgresql={"database": "orders"}
            )
        )

    stderr = ex.value.stderr.decode()
    assert "spec.postgresql.auths: Required value" in stderr


def test_non_postgresql_resource_cannot_have_postgresql(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My Network Resource
              address: "network.default.svc.cluster.local"
              postgresql:
                database: orders
                auths:
                  - password:
                      user: viewer
                      credential: prod-viewer
            """
        )

    stderr = ex.value.stderr.decode()
    assert (
        "PostgreSQL Resource requires postgresql; other Resource types do not allow it"
        in stderr
    )


def test_postgresql_resource_rejects_empty_database(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            postgresql_resource_object(
                unique_resource_name,
                postgresql={
                    "database": "",
                    "auths": [
                        {"password": {"user": "viewer", "credential": "prod-viewer"}}
                    ],
                },
            )
        )

    stderr = ex.value.stderr.decode()
    assert "spec.postgresql.database in body should be at least 1 chars long" in stderr


def test_postgresql_resource_must_have_at_least_one_auth(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            postgresql_resource_object(unique_resource_name, postgresql={"auths": []})
        )

    stderr = ex.value.stderr.decode()
    assert "spec.postgresql.auths" in stderr


@pytest.mark.parametrize(
    "auth",
    [
        {},
        {
            "password": {"user": "viewer", "credential": "prod-viewer"},
            "awsIam": {"user": "viewer", "region": "us-east-1"},
        },
    ],
)
def test_postgresql_resource_auth_must_have_exactly_one_auth_type(
    unique_resource_name, auth
):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            postgresql_resource_object(
                unique_resource_name, postgresql={"auths": [auth]}
            )
        )

    stderr = ex.value.stderr.decode()
    assert "spec.postgresql.auths[0]" in stderr


@pytest.mark.parametrize(
    ("auth", "field"),
    [
        ({"password": {"credential": "prod-viewer"}}, "password.user"),
        ({"password": {"user": "viewer"}}, "password.credential"),
        ({"password": {"user": "", "credential": "prod-viewer"}}, "password.user"),
        ({"password": {"user": "viewer", "credential": ""}}, "password.credential"),
        ({"awsIam": {"region": "us-east-1"}}, "awsIam.user"),
        ({"awsIam": {"user": "viewer"}}, "awsIam.region"),
        ({"awsIam": {"user": "", "region": "us-east-1"}}, "awsIam.user"),
        ({"awsIam": {"user": "viewer", "region": ""}}, "awsIam.region"),
        (
            {"awsIam": {"user": "viewer", "region": "us-east-1", "assumeRoleArn": ""}},
            "awsIam.assumeRoleArn",
        ),
        ({"gcpIam": {"instanceId": "orders-db"}}, "gcpIam.impersonateServiceAccount"),
        (
            {
                "gcpIam": {
                    "impersonateServiceAccount": "viewer@example.com",
                    "instanceId": "orders-db",
                }
            },
            "gcpIam.impersonateServiceAccount",
        ),
        (
            {
                "gcpIam": {
                    "impersonateServiceAccount": ".gserviceaccount.com",
                    "instanceId": "orders-db",
                }
            },
            "gcpIam.impersonateServiceAccount",
        ),
        (
            {"gcpIam": {"impersonateServiceAccount": "a@b.iam.gserviceaccount.com"}},
            "gcpIam.instanceId",
        ),
    ],
)
def test_postgresql_resource_rejects_invalid_auth(unique_resource_name, auth, field):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            postgresql_resource_object(
                unique_resource_name, postgresql={"auths": [auth]}
            )
        )

    stderr = ex.value.stderr.decode()
    assert f"spec.postgresql.auths[0].{field}" in stderr


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("instanceId", ""),
        ("instanceId", "Orders-db"),
        ("instanceId", "orders_db"),
        ("instanceId", "orders.db"),
        ("instanceId", "a" * 99),
        ("projectId", ""),
        ("projectId", "proj"),
        ("projectId", "My-project"),
        ("projectId", "1project"),
        ("projectId", "project-"),
        ("projectId", "my_project"),
        ("projectId", "a" * 31),
    ],
)
def test_postgresql_resource_rejects_invalid_gcp_iam_ids(
    unique_resource_name, field, value
):
    gcp_iam = {
        "impersonateServiceAccount": "a@b.iam.gserviceaccount.com",
        "instanceId": "orders-db",
    } | {field: value}

    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            postgresql_resource_object(
                unique_resource_name, postgresql={"auths": [{"gcpIam": gcp_iam}]}
            )
        )

    stderr = ex.value.stderr.decode()
    assert f"spec.postgresql.auths[0].gcpIam.{field} in body should match" in stderr


@pytest.mark.parametrize(
    "address", ["*.default.svc.cluster.local", "postgresql-?.int", "10.0.0.0/24"]
)
def test_postgresql_resource_rejects_wildcard_and_cidr_address(
    unique_resource_name, address
):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            postgresql_resource_object(unique_resource_name, address=address)
        )

    stderr = ex.value.stderr.decode()
    assert "PostgreSQL Resource address can't be a wildcard or a CIDR range" in stderr


def test_postgresql_resource_rejects_downstream_tls(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            postgresql_resource_object(
                unique_resource_name, downstream={"port": 5432, "tlsMode": "TLS13"}
            )
        )

    stderr = ex.value.stderr.decode()
    assert "PostgreSQL Resource does not support downstream TLS" in stderr


def test_kubernetes_resource_cannot_have_browser_shortcut(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My K8S Resource
              address: "foo.default.cluster.local"
              isBrowserShortcutEnabled: true
              type: Kubernetes
              gatewayRef:
                name: my-gateway
            """
        )

    stderr = ex.value.stderr.decode()
    assert (
        "isBrowserShortcutEnabled can only be set to true for Network Resources"
        in stderr
    )


@pytest.mark.parametrize("resource_type", ["Kubernetes", "WebApp", "PostgreSQL"])
def test_non_network_resource_cannot_have_protocols(
    unique_resource_name, resource_type
):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My Resource
              address: "foo.default.cluster.local"
              type: {resource_type}
              protocols:
                tcp:
                  policy: RESTRICTED
                  ports:
                    - start: 443
                      end: 443
            """
        )

    stderr = ex.value.stderr.decode()
    assert "protocols can only be set for Network Resources" in stderr


def test_remote_network_id(unique_resource_name):
    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
          name: {unique_resource_name}
        spec:
          name: My K8S Resource
          address: "foo.default.cluster.local"
          remoteNetworkId: "UmVtb3RlTmV0d29yazoxMjMK"
        """
    )

    assert result.returncode == 0

    data = kubectl_get("tgr", unique_resource_name)
    assert data["spec"]["remoteNetworkId"] == "UmVtb3RlTmV0d29yazoxMjMK"

    kubectl_delete("tgr", unique_resource_name)


def test_remote_network_id_invalid_pattern(unique_resource_name):
    with pytest.raises(subprocess.CalledProcessError) as ex:
        kubectl_create(
            f"""
            apiVersion: twingate.com/v1beta
            kind: TwingateResource
            metadata:
              name: {unique_resource_name}
            spec:
              name: My K8S Resource
              address: "foo.default.cluster.local"
              remoteNetworkId: "not valid!"
            """
        )

    stderr = ex.value.stderr.decode()
    assert "spec.remoteNetworkId in body should match" in stderr


def test_remote_network_id_is_immutable(unique_resource_name):
    result = kubectl_create(
        f"""
        apiVersion: twingate.com/v1beta
        kind: TwingateResource
        metadata:
          name: {unique_resource_name}
        spec:
          name: My K8S Resource
          address: "foo.default.cluster.local"
          remoteNetworkId: "UmVtb3RlTmV0d29yazoxMjMK"
        """
    )
    assert result.returncode == 0

    try:
        with pytest.raises(subprocess.CalledProcessError) as ex:
            kubectl_apply(
                f"""
                apiVersion: twingate.com/v1beta
                kind: TwingateResource
                metadata:
                  name: {unique_resource_name}
                spec:
                  name: My K8S Resource
                  address: "foo.default.cluster.local"
                  remoteNetworkId: "UmVtb3RlTmV0d29yazo0NTYK"
                """
            )

        stderr = ex.value.stderr.decode()
        assert "remoteNetworkId is immutable once set" in stderr
    finally:
        kubectl_delete("tgr", unique_resource_name)
