import ssl
from typing import cast

import kopf
import kubernetes
from urllib3.util import create_urllib3_context

from app.utils import join_host_port


class NonStrictX509RESTClientObject(kubernetes.client.rest.RESTClientObject):
    """A ``kubernetes`` REST client whose SSL context skips RFC 5280 strict checks."""

    def __init__(self, configuration: kubernetes.client.Configuration, *args, **kwargs):
        super().__init__(configuration, *args, **kwargs)
        pool_kw = self.pool_manager.connection_pool_kw
        # Inherit the pool's TLS settings (cert_reqs) and drop only the strict bit.
        context = create_urllib3_context(cert_reqs=pool_kw.get("cert_reqs"))
        context.verify_flags &= ~ssl.VERIFY_X509_STRICT
        # Loads the system roots when no CA is provided
        if not pool_kw.get("ca_certs"):
            context.load_default_certs()
        pool_kw["ssl_context"] = context


def k8s_read_namespaced_pod(
    namespace: str, name: str, kapi: kubernetes.client.CoreV1Api | None = None
) -> kubernetes.client.V1Pod | None:
    try:
        kapi = kapi or kubernetes.client.CoreV1Api()
        return kapi.read_namespaced_pod(name=name, namespace=namespace)
    except kubernetes.client.exceptions.ApiException as ex:
        if ex.status == 404:
            return None
        raise


def k8s_delete_pod(
    namespace: str,
    name: str,
    kapi: kubernetes.client.CoreV1Api | None = None,
    *,
    force: bool = False,
):
    kapi = kapi or kubernetes.client.CoreV1Api()
    if force:
        kapi.patch_namespaced_pod(
            name, namespace, body={"metadata": {"finalizers": None}}
        )
    kapi.delete_namespaced_pod(
        name, namespace, body=kubernetes.client.V1DeleteOptions(grace_period_seconds=0)
    )


def k8s_read_namespaced_deployment(
    namespace: str, name: str, kapi_apps: kubernetes.client.AppsV1Api | None = None
) -> kubernetes.client.V1Deployment | None:
    try:
        kapi_apps = kapi_apps or kubernetes.client.AppsV1Api()
        return kapi_apps.read_namespaced_deployment(name=name, namespace=namespace)
    except kubernetes.client.exceptions.ApiException as ex:
        if ex.status == 404:
            return None
        raise


def k8s_read_namespaced_secret(
    namespace: str, name: str, kapi: kubernetes.client.CoreV1Api | None = None
) -> kubernetes.client.V1Secret | None:
    try:
        kapi = kapi or kubernetes.client.CoreV1Api()

        return kapi.read_namespaced_secret(name=name, namespace=namespace)
    except kubernetes.client.exceptions.ApiException as ex:
        if ex.status == 404:
            return None

        raise


def k8s_get_twingate_custom_object(
    plural: str,
    namespace: str,
    name: str,
    kapi: kubernetes.client.CustomObjectsApi | None = None,
) -> dict | None:
    kapi = kapi or kubernetes.client.CustomObjectsApi()
    try:
        return cast(
            dict,
            kapi.get_namespaced_custom_object(
                "twingate.com", "v1beta", namespace, plural, name
            ),
        )
    except kubernetes.client.exceptions.ApiException as ex:
        if ex.status == 404:
            return None
        raise


def k8s_patch_twingate_custom_object(
    plural: str,
    namespace: str,
    name: str,
    patch,
    kapi: kubernetes.client.CustomObjectsApi | None = None,
) -> None:
    """Persist a reconcile patch-shim's ``.spec`` / ``.status`` to a Twingate object.

    Lets the cross-resource event handlers drive the shared reconcile functions
    (which only mutate ``patch.spec`` / ``patch.status``) even though they have no
    kopf ``patch`` of their own.
    """
    body = {
        key: value
        for key, value in (("spec", patch.spec), ("status", patch.status))
        if value
    }
    if not body:
        return

    kapi = kapi or kubernetes.client.CustomObjectsApi()
    kapi.patch_namespaced_custom_object(
        "twingate.com", "v1beta", namespace, plural, name, body
    )


def resolve_ref_to_twingate_id(
    plural: str, namespace: str, name: str, *, delay: int = 30
) -> str:
    """Resolve a reference to another Twingate CRD into its backend ``spec.id``.

    Raises ``kopf.TemporaryError`` (so the handler retries) when the referenced
    object does not exist yet or has not finished syncing to the backend.
    """
    obj = k8s_get_twingate_custom_object(plural, namespace, name)
    if obj is None:
        raise kopf.TemporaryError(
            f"Referenced {plural} '{name}' in namespace '{namespace}' not found.",
            delay=delay,
        )

    if backend_id := obj.get("spec", {}).get("id"):
        return backend_id

    raise kopf.TemporaryError(
        f"Referenced {plural} '{name}' in namespace '{namespace}' "
        "has not synced to Twingate yet.",
        delay=delay,
    )


def resolve_service_address(
    namespace: str, name: str, port: int, *, delay: int = 30
) -> str:
    """Resolve a Kubernetes Service to a ``host:port`` address.

    For a ``LoadBalancer`` Service the host comes from
    ``status.loadBalancer.ingress`` (raising ``kopf.TemporaryError`` so the
    caller retries until it is provisioned); otherwise the host is the
    in-cluster DNS name ``<name>.<namespace>.svc.cluster.local``.
    """
    capi = kubernetes.client.CoreV1Api()
    try:
        service = capi.read_namespaced_service(name, namespace)
    except kubernetes.client.exceptions.ApiException as ex:
        if ex.status == 404:
            raise kopf.TemporaryError(
                f"Service '{name}' in namespace '{namespace}' not found.",
                delay=delay,
            ) from ex
        raise

    service_type = service.spec.type if service.spec else None
    if service_type == "LoadBalancer":
        load_balancer = service.status.load_balancer if service.status else None
        ingress = (load_balancer.ingress or []) if load_balancer else []
        host = (ingress[0].ip or ingress[0].hostname) if ingress else None
        if not host:
            raise kopf.TemporaryError(
                f"Service '{name}' in namespace '{namespace}' LoadBalancer "
                "is not ready.",
                delay=delay,
            )
    elif service_type in ("ClusterIP", "NodePort"):
        # Both have a stable in-cluster DNS name resolving to the ClusterIP.
        host = f"{name}.{namespace}.svc.cluster.local"
    else:
        # ExternalName (and anything else) has no in-cluster address to use.
        raise kopf.PermanentError(
            f"Service '{name}' in namespace '{namespace}' has unsupported type "
            f"'{service_type}'; expected ClusterIP, NodePort, or LoadBalancer."
        )

    return f"{host}:{port}"


def _load_balancer_host(status) -> str | None:
    """Host of the first ``status.loadBalancer.ingress`` entry, if provisioned.

    Prefers ``hostname`` over ``ip``: providers that publish a hostname (e.g. AWS
    ELB/ALB) keep it stable while the IPs behind it change.
    """
    load_balancer = status.load_balancer if status else None
    ingress = (load_balancer.ingress or []) if load_balancer else []
    if not ingress:
        return None

    return ingress[0].hostname or ingress[0].ip or None


def resolve_load_balancer_host(
    kind: str, namespace: str, name: str, *, delay: int = 30
) -> str:
    """Resolve a ``Service`` or ``Ingress`` to the host of its load balancer.

    Reads ``status.loadBalancer.ingress[0]`` (``hostname``, falling back to ``ip``).
    Raises ``kopf.TemporaryError`` (so the caller retries) while the object does not
    exist or its load balancer has not been provisioned yet, and
    ``kopf.PermanentError`` for a Service that will never get one.
    """
    obj: kubernetes.client.V1Service | kubernetes.client.V1Ingress
    try:
        if kind == "Service":
            obj = kubernetes.client.CoreV1Api().read_namespaced_service(name, namespace)
            service_type = obj.spec.type if obj.spec else None
            if service_type != "LoadBalancer":
                raise kopf.PermanentError(
                    f"Service '{name}' in namespace '{namespace}' has type "
                    f"'{service_type}'; addressFrom.serviceRef requires a "
                    "LoadBalancer Service."
                )
        elif kind == "Ingress":
            obj = kubernetes.client.NetworkingV1Api().read_namespaced_ingress(
                name, namespace
            )
        else:
            raise ValueError(f"Unsupported load balancer source kind {kind!r}")
    except kubernetes.client.exceptions.ApiException as ex:
        if ex.status == 404:
            raise kopf.TemporaryError(
                f"{kind} '{name}' in namespace '{namespace}' not found.",
                delay=delay,
            ) from ex
        raise

    if host := _load_balancer_host(obj.status):
        return host

    raise kopf.TemporaryError(
        f"{kind} '{name}' in namespace '{namespace}' has no load balancer address yet.",
        delay=delay,
    )
