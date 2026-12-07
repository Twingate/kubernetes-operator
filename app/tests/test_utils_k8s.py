import importlib
import ssl
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import kopf
import kubernetes
import pytest
from urllib3.util import create_urllib3_context

from app.auth import K8S_API_SERVER_STRICT_X509_VERIFICATION_ENV
from app.utils_k8s import (
    NonStrictX509RESTClientObject,
    k8s_delete_pod,
    k8s_get_twingate_custom_object,
    k8s_patch_twingate_custom_object,
    k8s_read_namespaced_deployment,
    k8s_read_namespaced_pod,
    k8s_read_namespaced_secret,
    resolve_load_balancer_host,
    resolve_ref_to_twingate_id,
    resolve_service_address,
)


class TestReadNamespacedPod:
    def test_handles_404_returns_none(self, k8s_core_client_mock):
        k8s_core_client_mock.read_namespaced_pod.side_effect = (
            kubernetes.client.exceptions.ApiException(status=404)
        )
        assert k8s_read_namespaced_pod("default", "test") is None

    def test_reraises_non_404_exceptions(self, k8s_core_client_mock):
        k8s_core_client_mock.read_namespaced_pod.side_effect = (
            kubernetes.client.exceptions.ApiException(status=500)
        )
        with pytest.raises(kubernetes.client.exceptions.ApiException):
            k8s_read_namespaced_pod("default", "test")


class TestDeletePod:
    def test_calls_patch_when_force(self, k8s_core_client_mock):
        k8s_core_client_mock.patch_namespaced_pod.return_value = None
        k8s_core_client_mock.delete_namespaced_pod.return_value = None

        k8s_delete_pod("default", "test", force=True)

        k8s_core_client_mock.patch_namespaced_pod.assert_called_once()
        k8s_core_client_mock.delete_namespaced_pod.assert_called_once()

    def test_calls_only_delete_when_not_force(self, k8s_core_client_mock):
        k8s_core_client_mock.patch_namespaced_pod.return_value = None
        k8s_core_client_mock.delete_namespaced_pod.return_value = None

        k8s_delete_pod("default", "test", force=False)

        k8s_core_client_mock.patch_namespaced_pod.assert_not_called()
        k8s_core_client_mock.delete_namespaced_pod.assert_called_once()


class TestReadNamespacedDeployment:
    def test_handles_404_returns_none(self, k8s_apps_client_mock):
        k8s_apps_client_mock.read_namespaced_deployment.side_effect = (
            kubernetes.client.exceptions.ApiException(status=404)
        )
        assert k8s_read_namespaced_deployment("default", "test") is None

    def test_reraises_non_404_exceptions(self, k8s_apps_client_mock):
        k8s_apps_client_mock.read_namespaced_deployment.side_effect = (
            kubernetes.client.exceptions.ApiException(status=500)
        )
        with pytest.raises(kubernetes.client.exceptions.ApiException):
            k8s_read_namespaced_deployment("default", "test")


class TestReadNamespacedSecret:
    def test_handles_404_returns_none(self, k8s_core_client_mock):
        k8s_core_client_mock.read_namespaced_secret.side_effect = (
            kubernetes.client.exceptions.ApiException(status=404)
        )
        assert k8s_read_namespaced_secret("default", "test") is None

    def test_reraises_non_404_exceptions(self, k8s_core_client_mock):
        k8s_core_client_mock.read_namespaced_secret.side_effect = (
            kubernetes.client.exceptions.ApiException(status=500)
        )
        with pytest.raises(kubernetes.client.exceptions.ApiException):
            k8s_read_namespaced_secret("default", "test")


class TestGetTwingateCustomObject:
    def test_get_twingate_custom_object_returns_object(self):
        kapi = MagicMock()
        kapi.get_namespaced_custom_object.return_value = {"spec": {"id": "ca-1"}}

        result = k8s_get_twingate_custom_object(
            "twingatecertificateauthorities", "default", "my-ca", kapi=kapi
        )

        assert result == {"spec": {"id": "ca-1"}}
        kapi.get_namespaced_custom_object.assert_called_once_with(
            "twingate.com",
            "v1beta",
            "default",
            "twingatecertificateauthorities",
            "my-ca",
        )

    def test_get_twingate_custom_object_returns_none_on_404(self):
        kapi = MagicMock()
        kapi.get_namespaced_custom_object.side_effect = (
            kubernetes.client.exceptions.ApiException(status=404)
        )

        assert (
            k8s_get_twingate_custom_object("plural", "default", "name", kapi=kapi)
            is None
        )

    def test_get_twingate_custom_object_reraises_non_404(self):
        kapi = MagicMock()
        kapi.get_namespaced_custom_object.side_effect = (
            kubernetes.client.exceptions.ApiException(status=500)
        )

        with pytest.raises(kubernetes.client.exceptions.ApiException):
            k8s_get_twingate_custom_object("plural", "default", "name", kapi=kapi)

    @patch("app.utils_k8s.kubernetes.client.CustomObjectsApi")
    def test_get_twingate_custom_object_defaults_api_client(self, custom_api_mock):
        custom_api_mock.return_value.get_namespaced_custom_object.return_value = {
            "a": 1
        }

        result = k8s_get_twingate_custom_object("plural", "default", "name")

        assert result == {"a": 1}
        custom_api_mock.assert_called_once()


class TestPatchTwingateCustomObject:
    def test_patches_spec_and_status_together(self):
        kapi = MagicMock()
        patch = SimpleNamespace(spec={"id": "ca-1"}, status={"ok": True})

        k8s_patch_twingate_custom_object(
            "twingatecertificateauthorities", "default", "my-ca", patch, kapi=kapi
        )

        kapi.patch_namespaced_custom_object.assert_called_once_with(
            "twingate.com",
            "v1beta",
            "default",
            "twingatecertificateauthorities",
            "my-ca",
            {"spec": {"id": "ca-1"}, "status": {"ok": True}},
        )

    def test_no_op_when_empty(self):
        kapi = MagicMock()
        patch = SimpleNamespace(spec={}, status={})

        k8s_patch_twingate_custom_object("plural", "default", "name", patch, kapi=kapi)

        kapi.patch_namespaced_custom_object.assert_not_called()


class TestResolveRefToTwingateId:
    @patch("app.utils_k8s.k8s_get_twingate_custom_object")
    def test_resolve_ref_returns_twingate_id(self, get_obj_mock):
        get_obj_mock.return_value = {"spec": {"id": "ca-backend-id"}}

        result = resolve_ref_to_twingate_id(
            "twingatecertificateauthorities", "default", "my-ca"
        )

        assert result == "ca-backend-id"
        get_obj_mock.assert_called_once_with(
            "twingatecertificateauthorities", "default", "my-ca"
        )

    @patch("app.utils_k8s.k8s_get_twingate_custom_object")
    def test_resolve_ref_missing_object_raises_temporary_error(self, get_obj_mock):
        get_obj_mock.return_value = None

        with pytest.raises(kopf.TemporaryError):
            resolve_ref_to_twingate_id(
                "twingatecertificateauthorities", "default", "my-ca"
            )

    @patch("app.utils_k8s.k8s_get_twingate_custom_object")
    def test_resolve_ref_not_synced_raises_temporary_error(self, get_obj_mock):
        # Object exists but has not been assigned a backend id yet.
        get_obj_mock.return_value = {"spec": {}}

        with pytest.raises(kopf.TemporaryError):
            resolve_ref_to_twingate_id(
                "twingatecertificateauthorities", "default", "my-ca"
            )


def _service(service_type: str, ingress: list | None = None) -> MagicMock:
    service = MagicMock()
    service.spec.type = service_type
    if ingress is None:
        service.status.load_balancer.ingress = None
    else:
        service.status.load_balancer.ingress = ingress
    return service


class TestResolveServiceAddress:
    @patch("app.utils_k8s.kubernetes.client.CoreV1Api")
    def test_cluster_ip_resolves_to_dns_name(self, core_api_mock):
        core_api_mock.return_value.read_namespaced_service.return_value = _service(
            "ClusterIP"
        )

        address = resolve_service_address("twingate", "gateway", 443)

        assert address == "gateway.twingate.svc.cluster.local:443"

    @patch("app.utils_k8s.kubernetes.client.CoreV1Api")
    def test_node_port_resolves_to_dns_name(self, core_api_mock):
        core_api_mock.return_value.read_namespaced_service.return_value = _service(
            "NodePort"
        )

        address = resolve_service_address("twingate", "gateway", 443)

        assert address == "gateway.twingate.svc.cluster.local:443"

    @patch("app.utils_k8s.kubernetes.client.CoreV1Api")
    def test_unsupported_service_type_raises_permanent_error(self, core_api_mock):
        core_api_mock.return_value.read_namespaced_service.return_value = _service(
            "ExternalName"
        )

        with pytest.raises(kopf.PermanentError):
            resolve_service_address("twingate", "gateway", 443)

    @pytest.mark.parametrize(
        ("ip", "expected"),
        [("203.0.113.10", "203.0.113.10:8443"), ("2001:db8::1", "[2001:db8::1]:8443")],
    )
    @patch("app.utils_k8s.kubernetes.client.CoreV1Api")
    def test_load_balancer_resolves_to_ip(self, core_api_mock, ip, expected):
        ingress = [MagicMock(ip=ip, hostname=None)]
        core_api_mock.return_value.read_namespaced_service.return_value = _service(
            "LoadBalancer", ingress
        )

        address = resolve_service_address("twingate", "gateway", 8443)

        assert address == expected

    @patch("app.utils_k8s.kubernetes.client.CoreV1Api")
    def test_load_balancer_resolves_to_hostname(self, core_api_mock):
        ingress = [MagicMock(ip=None, hostname="lb.example.com")]
        core_api_mock.return_value.read_namespaced_service.return_value = _service(
            "LoadBalancer", ingress
        )

        address = resolve_service_address("twingate", "gateway", 443)

        assert address == "lb.example.com:443"

    @patch("app.utils_k8s.kubernetes.client.CoreV1Api")
    def test_load_balancer_not_ready_raises_temporary_error(self, core_api_mock):
        core_api_mock.return_value.read_namespaced_service.return_value = _service(
            "LoadBalancer", ingress=[]
        )

        with pytest.raises(kopf.TemporaryError):
            resolve_service_address("twingate", "gateway", 443)

    @patch("app.utils_k8s.kubernetes.client.CoreV1Api")
    def test_missing_service_raises_temporary_error(self, core_api_mock):
        core_api_mock.return_value.read_namespaced_service.side_effect = (
            kubernetes.client.exceptions.ApiException(status=404)
        )

        with pytest.raises(kopf.TemporaryError):
            resolve_service_address("twingate", "gateway", 443)


class TestNonStrictX509RESTClientObject:
    def test_clears_only_the_strict_flag(self):
        baseline = create_urllib3_context()

        context = NonStrictX509RESTClientObject(
            kubernetes.client.Configuration()
        ).pool_manager.connection_pool_kw["ssl_context"]

        # Guard against over-clearing: only the strict bit may go, while the
        # intermediate-CA trust, certificate validation, and hostname checks must
        # stay enforced.
        assert context.verify_flags == baseline.verify_flags & ~ssl.VERIFY_X509_STRICT
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is True

    def test_with_insecure_ssl_configuration(self):
        configuration = kubernetes.client.Configuration()
        configuration.verify_ssl = False

        context = NonStrictX509RESTClientObject(
            configuration
        ).pool_manager.connection_pool_kw["ssl_context"]

        assert not context.verify_flags & ssl.VERIFY_X509_STRICT
        assert context.verify_mode == ssl.CERT_NONE
        assert context.check_hostname is False

    def test_trusts_system_roots_when_no_ca_is_configured(self):
        configuration = kubernetes.client.Configuration()
        assert configuration.ssl_ca_cert is None

        context = NonStrictX509RESTClientObject(
            configuration
        ).pool_manager.connection_pool_kw["ssl_context"]

        system_roots = ssl.create_default_context().cert_store_stats()
        assert context.cert_store_stats() == system_roots

    def test_loads_no_system_roots_when_a_ca_is_configured(self):
        # urllib3 loads the configured CA into the context itself on connect, so
        # the context must start empty or the system roots would widen the trust.
        configuration = kubernetes.client.Configuration()
        configuration.ssl_ca_cert = "/path/to/ca.crt"

        context = NonStrictX509RESTClientObject(
            configuration
        ).pool_manager.connection_pool_kw["ssl_context"]

        assert context.cert_store_stats()["x509"] == 0


@pytest.fixture
def fresh_main_import(monkeypatch):
    # import main.py fresh per test, and undo its class swap.
    monkeypatch.setattr(
        kubernetes.client.rest,
        "RESTClientObject",
        NonStrictX509RESTClientObject.__base__,
    )
    sys.modules.pop("main", None)


class TestMainKubernetesClientGate:
    def test_relaxes_the_kubernetes_client_when_strict_verification_is_disabled(
        self, monkeypatch, fresh_main_import
    ):
        monkeypatch.setenv(K8S_API_SERVER_STRICT_X509_VERIFICATION_ENV, "true")

        importlib.import_module("main")

        assert kubernetes.client.rest.RESTClientObject is NonStrictX509RESTClientObject

        # New API object should use the non-strict pool
        rest_client = kubernetes.client.CoreV1Api().api_client.rest_client
        assert isinstance(rest_client, NonStrictX509RESTClientObject)
        context = rest_client.pool_manager.connection_pool_kw["ssl_context"]
        assert not context.verify_flags & ssl.VERIFY_X509_STRICT

    def test_keeps_the_kubernetes_client_strict_by_default(
        self, monkeypatch, fresh_main_import
    ):
        monkeypatch.delenv(K8S_API_SERVER_STRICT_X509_VERIFICATION_ENV, raising=False)

        importlib.import_module("main")

        assert (
            kubernetes.client.rest.RESTClientObject
            is NonStrictX509RESTClientObject.__base__
        )
        rest_client = kubernetes.client.CoreV1Api().api_client.rest_client
        assert "ssl_context" not in rest_client.pool_manager.connection_pool_kw


def _lb_ingress(hostname: str | None = None, ip: str | None = None) -> MagicMock:
    return MagicMock(hostname=hostname, ip=ip)


def _ingress(lb_ingress: list | None = None) -> MagicMock:
    ingress = MagicMock()
    ingress.status.load_balancer.ingress = lb_ingress
    return ingress


class TestResolveLoadBalancerHost:
    @patch("app.utils_k8s.kubernetes.client.CoreV1Api")
    def test_service_resolves_to_hostname(self, core_api_mock):
        core_api_mock.return_value.read_namespaced_service.return_value = _service(
            "LoadBalancer", [_lb_ingress(hostname="a1b2.elb.amazonaws.com")]
        )

        assert (
            resolve_load_balancer_host("Service", "default", "my-lb")
            == "a1b2.elb.amazonaws.com"
        )
        core_api_mock.return_value.read_namespaced_service.assert_called_once_with(
            "my-lb", "default"
        )

    @patch("app.utils_k8s.kubernetes.client.CoreV1Api")
    def test_service_falls_back_to_ip(self, core_api_mock):
        core_api_mock.return_value.read_namespaced_service.return_value = _service(
            "LoadBalancer", [_lb_ingress(ip="203.0.113.10")]
        )

        assert resolve_load_balancer_host("Service", "default", "my-lb") == (
            "203.0.113.10"
        )

    @patch("app.utils_k8s.kubernetes.client.CoreV1Api")
    def test_prefers_hostname_over_ip(self, core_api_mock):
        core_api_mock.return_value.read_namespaced_service.return_value = _service(
            "LoadBalancer",
            [_lb_ingress(hostname="a1b2.elb.amazonaws.com", ip="203.0.113.10")],
        )

        assert resolve_load_balancer_host("Service", "default", "my-lb") == (
            "a1b2.elb.amazonaws.com"
        )

    @pytest.mark.parametrize("lb_ingress", [None, [], [_lb_ingress()]])
    @patch("app.utils_k8s.kubernetes.client.CoreV1Api")
    def test_service_without_load_balancer_yet_retries(self, core_api_mock, lb_ingress):
        core_api_mock.return_value.read_namespaced_service.return_value = _service(
            "LoadBalancer", lb_ingress
        )

        with pytest.raises(kopf.TemporaryError, match="no load balancer address"):
            resolve_load_balancer_host("Service", "default", "my-lb")

    @pytest.mark.parametrize("service_type", ["ClusterIP", "NodePort", "ExternalName"])
    @patch("app.utils_k8s.kubernetes.client.CoreV1Api")
    def test_service_that_is_not_a_load_balancer_fails_permanently(
        self, core_api_mock, service_type
    ):
        core_api_mock.return_value.read_namespaced_service.return_value = _service(
            service_type
        )

        with pytest.raises(kopf.PermanentError, match="requires a LoadBalancer"):
            resolve_load_balancer_host("Service", "default", "my-lb")

    @patch("app.utils_k8s.kubernetes.client.NetworkingV1Api")
    def test_ingress_resolves_to_hostname(self, networking_api_mock):
        read = networking_api_mock.return_value.read_namespaced_ingress
        read.return_value = _ingress(
            [_lb_ingress(hostname="internal-my-app-1234.us-east-1.elb.amazonaws.com")]
        )

        assert (
            resolve_load_balancer_host("Ingress", "my-app", "my-app")
            == "internal-my-app-1234.us-east-1.elb.amazonaws.com"
        )
        read.assert_called_once_with("my-app", "my-app")

    @patch("app.utils_k8s.kubernetes.client.NetworkingV1Api")
    def test_ingress_without_load_balancer_yet_retries(self, networking_api_mock):
        read = networking_api_mock.return_value.read_namespaced_ingress
        read.return_value = _ingress(None)

        with pytest.raises(kopf.TemporaryError):
            resolve_load_balancer_host("Ingress", "default", "my-app")

    @pytest.mark.parametrize(
        ("kind", "api", "method"),
        [
            ("Service", "CoreV1Api", "read_namespaced_service"),
            ("Ingress", "NetworkingV1Api", "read_namespaced_ingress"),
        ],
    )
    def test_missing_object_retries(self, kind, api, method):
        with patch(f"app.utils_k8s.kubernetes.client.{api}") as api_mock:
            getattr(
                api_mock.return_value, method
            ).side_effect = kubernetes.client.exceptions.ApiException(status=404)

            with pytest.raises(kopf.TemporaryError, match="not found"):
                resolve_load_balancer_host(kind, "default", "my-app")

    @patch("app.utils_k8s.kubernetes.client.NetworkingV1Api")
    def test_reraises_non_404_exceptions(self, networking_api_mock):
        read = networking_api_mock.return_value.read_namespaced_ingress
        read.side_effect = kubernetes.client.exceptions.ApiException(status=403)

        with pytest.raises(kubernetes.client.exceptions.ApiException):
            resolve_load_balancer_host("Ingress", "default", "my-app")

    def test_unsupported_kind(self):
        with pytest.raises(ValueError, match="Unsupported"):
            resolve_load_balancer_host("Gateway", "default", "my-app")
