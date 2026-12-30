import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


CHART = Path(__file__).resolve().parents[1]
HELM = os.environ.get("HELM_BIN") or shutil.which("helm")


def render(values=None, namespace="personel", kube_version="1.35.0"):
    if not HELM:
        raise RuntimeError("Install Helm or set HELM_BIN to the Helm executable")
    with tempfile.TemporaryDirectory() as directory:
        overrides = Path(directory) / "values.yaml"
        overrides.write_text(yaml.safe_dump(values or {}), encoding="utf-8")
        result = subprocess.run(
            [
                HELM, "template", "personel", str(CHART),
                "--namespace", namespace, "--kube-version", kube_version,
                "--values", str(overrides),
            ],
            check=True, capture_output=True, text=True, encoding="utf-8",
        )
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def resources(documents, kind):
    return [doc for doc in documents if doc["kind"] == kind]


def named(documents, kind, name):
    return next(
        doc for doc in resources(documents, kind)
        if doc["metadata"]["name"] == name
    )


class GatewayTests(unittest.TestCase):
    def assert_routing_contract(self, documents, namespace="personel"):
        gateways = resources(documents, "Gateway")
        self.assertEqual(len(gateways), 1)
        gateway = gateways[0]
        self.assertEqual(gateway["apiVersion"], "gateway.networking.k8s.io/v1")
        self.assertEqual(gateway["metadata"]["namespace"], namespace)
        listeners = {item["name"]: item for item in gateway["spec"]["listeners"]}
        services = {
            (doc["metadata"].get("namespace", namespace), doc["metadata"]["name"]): doc
            for doc in resources(documents, "Service")
        }
        for route in resources(documents, "HTTPRoute"):
            self.assertEqual(route["apiVersion"], "gateway.networking.k8s.io/v1")
            self.assertEqual(route["metadata"]["namespace"], namespace)
            for parent in route["spec"]["parentRefs"]:
                self.assertEqual(parent["name"], gateway["metadata"]["name"])
                listener = listeners[parent["sectionName"]]
                self.assertEqual(
                    listener["allowedRoutes"]["namespaces"]["from"], "Same"
                )
                if listener["protocol"] == "HTTPS":
                    self.assertIn(listener["hostname"], route["spec"]["hostnames"])
            for rule in route["spec"]["rules"]:
                for backend in rule.get("backendRefs", []):
                    if backend.get("namespace", namespace) != namespace:
                        continue  # baska release'in servisi (elektraweb file-uploader)
                    service = services[(namespace, backend["name"])]
                    self.assertIn(
                        backend["port"],
                        [port["port"] for port in service["spec"]["ports"]],
                    )
        self.assertFalse(resources(documents, "Ingress"))
        self.assertFalse(resources(documents, "VirtualService"))

    def test_default_local_gateway(self):
        documents = render()
        self.assert_routing_contract(documents)
        self.assertEqual(len(resources(documents, "HTTPRoute")), 4)
        self.assertFalse(resources(documents, "Certificate"))
        gateway = named(documents, "Gateway", "personel-gateway")
        self.assertEqual(
            gateway["metadata"]["annotations"]["networking.istio.io/service-type"],
            "ClusterIP",
        )
        options = named(documents, "ConfigMap", "personel-gateway-options")["data"]
        deployment = yaml.safe_load(options["deployment"])["spec"]
        self.assertEqual(deployment["replicas"], 1)
        self.assertEqual(deployment["strategy"], {
            "type": "Recreate", "rollingUpdate": None,
        })
        pod = deployment["template"]["spec"]
        self.assertIs(pod["hostNetwork"], True)
        self.assertEqual(pod["dnsPolicy"], "ClusterFirstWithHostNet")
        self.assertEqual(pod["securityContext"]["sysctls"], [])
        security = pod["containers"][0]["securityContext"]
        self.assertEqual(security["runAsUser"], 0)
        self.assertIs(security["runAsNonRoot"], False)
        self.assertIs(security["privileged"], False)
        self.assertIs(security["allowPrivilegeEscalation"], False)
        self.assertEqual(security["capabilities"], {
            "drop": ["ALL"], "add": ["NET_BIND_SERVICE"],
        })
        self.assertNotIn("affinity", pod)
        self.assertNotIn("horizontalPodAutoscaler", options)

    def test_multi_node_host_network_runs_one_gateway_per_node(self):
        documents = render({"istio": {"gateway": {"name": "hr-edge", "replicas": 2}}})
        self.assert_routing_contract(documents)
        options = named(documents, "ConfigMap", "hr-edge-options")["data"]
        deployment = yaml.safe_load(options["deployment"])["spec"]
        self.assertEqual(deployment["replicas"], 2)
        self.assertEqual(deployment["strategy"], {
            "type": "RollingUpdate",
            "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1},
        })
        pod = deployment["template"]["spec"]
        self.assertIs(pod["hostNetwork"], True)
        self.assertNotIn("nodeSelector", pod)
        self.assertEqual(pod["affinity"], {"podAntiAffinity": {
            "requiredDuringSchedulingIgnoredDuringExecution": [{
                "topologyKey": "kubernetes.io/hostname",
                "labelSelector": {"matchLabels": {
                    "gateway.networking.k8s.io/gateway-name": "hr-edge",
                }},
            }],
        }})
        security = pod["containers"][0]["securityContext"]
        self.assertIs(security["privileged"], False)
        self.assertEqual(security["capabilities"]["add"], ["NET_BIND_SERVICE"])

    def test_files_route_uses_elektraweb_file_uploader(self):
        documents = render()
        self.assertFalse([d for d in documents if d["kind"] == "Deployment"
                          and d["metadata"]["name"] == "file-uploader"])
        route = named(documents, "HTTPRoute", "nodejs-http")
        files, catch_all = route["spec"]["rules"]
        self.assertEqual(files["matches"][0]["path"], {
            "type": "PathPrefix", "value": "/files",
        })
        self.assertEqual(files["backendRefs"], [{
            "name": "file-uploader", "namespace": "default", "port": 80,
        }])
        self.assertEqual(files["timeouts"]["request"], "600s")
        cors = files["filters"][0]["cors"]
        self.assertEqual(cors["maxAge"], 86400)
        self.assertIn("Authorization", cors["allowHeaders"])
        self.assertIn("PUT", cors["allowMethods"])
        self.assertEqual(catch_all["backendRefs"], [{"name": "nodejs-http", "port": 8080}])
        self.assertEqual(catch_all["timeouts"]["request"], "600s")
        grant = named(documents, "ReferenceGrant", "file-uploader")
        self.assertEqual(grant["metadata"]["namespace"], "default")
        self.assertEqual(grant["spec"]["from"], [{
            "group": "gateway.networking.k8s.io", "kind": "HTTPRoute",
            "namespace": "personel",
        }])
        self.assertEqual(grant["spec"]["to"], [{
            "group": "", "kind": "Service", "name": "file-uploader",
        }])
        # ayni namespace'te ReferenceGrant gerekmez
        documents = render({"fileUploader": {"namespace": "personel"}})
        self.assertFalse(resources(documents, "ReferenceGrant"))
        route = named(documents, "HTTPRoute", "nodejs-http")
        self.assertEqual(route["spec"]["rules"][0]["backendRefs"], [{
            "name": "file-uploader", "namespace": "personel", "port": 80,
        }])
        # tamamen kapatilabilir
        documents = render({"fileUploader": {"enabled": False}})
        route = named(documents, "HTTPRoute", "nodejs-http")
        self.assertEqual(len(route["spec"]["rules"]), 1)
        self.assertFalse(resources(documents, "ReferenceGrant"))

    def test_http_redirect_and_plain_http_mode(self):
        documents = render()
        redirect = named(documents, "HTTPRoute", "personel-gateway-https-redirect")
        self.assertEqual(redirect["spec"]["parentRefs"][0]["sectionName"], "http")
        self.assertEqual(redirect["spec"]["rules"][0]["filters"][0], {
            "type": "RequestRedirect",
            "requestRedirect": {"scheme": "https", "port": 443, "statusCode": 301},
        })
        documents = render({"istio": {"httpsRedirect": False}})
        self.assert_routing_contract(documents)
        self.assertEqual(len(resources(documents, "HTTPRoute")), 3)
        for route in resources(documents, "HTTPRoute"):
            self.assertEqual(
                [parent["sectionName"] for parent in route["spec"]["parentRefs"]],
                ["https-" + {
                    "nodejs-http": "worker", "angus": "angus",
                    "reportingcore": "reporting",
                }[route["metadata"]["name"]], "http"],
            )

    def test_cloud_preserves_unprivileged_defaults(self):
        annotations = {"service.beta.kubernetes.io/port_443_health-probe_port": "15021"}
        documents = render({"istio": {"gateway": {
            "hostNetwork": False, "replicas": 2,
            "serviceAnnotations": annotations,
        }}})
        self.assert_routing_contract(documents)
        gateway = resources(documents, "Gateway")[0]
        self.assertEqual(
            gateway["metadata"]["annotations"]["networking.istio.io/service-type"],
            "LoadBalancer",
        )
        self.assertEqual(gateway["spec"]["infrastructure"]["annotations"], annotations)
        options = named(documents, "ConfigMap", "personel-gateway-options")["data"]
        deployment = yaml.safe_load(options["deployment"])["spec"]
        self.assertEqual(deployment["replicas"], 2)
        self.assertNotIn("strategy", deployment)
        self.assertEqual(deployment["template"]["spec"], {"hostNetwork": False})
        self.assertNotIn("horizontalPodAutoscaler", options)

    def test_custom_name_namespace_and_node(self):
        documents = render({"istio": {"gateway": {
            "name": "hr-edge", "nodeSelector": {"kubernetes.io/hostname": "hotel-01"},
        }}}, namespace="custom")
        self.assert_routing_contract(documents, namespace="custom")
        gateway = named(documents, "Gateway", "hr-edge")
        self.assertEqual(
            gateway["spec"]["infrastructure"]["parametersRef"]["name"],
            "hr-edge-options",
        )
        options = named(documents, "ConfigMap", "hr-edge-options")["data"]
        pod = yaml.safe_load(options["deployment"])["spec"]["template"]["spec"]
        self.assertEqual(pod["nodeSelector"], {"kubernetes.io/hostname": "hotel-01"})

    def test_certificates_match_every_tls_listener(self):
        values = {
            "worker": {"sslClusterIssuer": "letsencrypt-prod"},
            "angus": {"sslClusterIssuer": "letsencrypt-prod"},
            "reporting": {"sslIssuer": "internal-ca"},
        }
        documents = render(values)
        self.assert_routing_contract(documents)
        certificates = resources(documents, "Certificate")
        self.assertEqual(len(certificates), 3)
        by_secret = {cert["spec"]["secretName"]: cert for cert in certificates}
        gateway = resources(documents, "Gateway")[0]
        for listener in gateway["spec"]["listeners"]:
            if listener["protocol"] != "HTTPS":
                continue
            cert = by_secret[listener["tls"]["certificateRefs"][0]["name"]]
            self.assertIn(listener["hostname"], cert["spec"]["dnsNames"])
            self.assertEqual(cert["metadata"]["namespace"], "personel")
        reporting = named(documents, "Certificate", "reporting-cert")
        self.assertEqual(reporting["spec"]["issuerRef"], {
            "name": "internal-ca", "kind": "Issuer",
        })

    def test_shared_certificate_combines_hostnames(self):
        values = {
            "worker": {"tlsSecretName": "shared", "sslClusterIssuer": "prod"},
            "angus": {"tlsSecretName": "shared", "sslClusterIssuer": "prod"},
        }
        certificates = resources(render(values), "Certificate")
        self.assertEqual(len(certificates), 1)
        self.assertEqual(
            certificates[0]["spec"]["dnsNames"], ["personelapi", "personel"]
        )

    def test_disabled_gateway_emits_no_edge_resources(self):
        values = {"fileUploader": {"enabled": True}, "istio": {"enabled": False}}
        documents = render(values)
        for kind in ("Gateway", "HTTPRoute", "Certificate", "ReferenceGrant",
                     "DestinationRule", "VirtualService", "Ingress"):
            self.assertFalse(resources(documents, kind))
        self.assertTrue(resources(documents, "Deployment"))

    def test_disabled_optional_services_have_no_routes_or_listeners(self):
        documents = render({
            "angus": {"install": False}, "reporting": {"install": False},
        })
        self.assertEqual(len(resources(documents, "HTTPRoute")), 2)
        gateway = resources(documents, "Gateway")[0]
        self.assertEqual(
            [item["name"] for item in gateway["spec"]["listeners"]],
            ["http", "https-worker"],
        )

    def test_attach_mode_shares_elektraweb_gateway(self):
        values = {"istio": {"gateway": {
            "create": False, "name": "elektraweb-gateway", "namespace": "default",
        }}}
        documents = render(values)
        self.assertFalse(resources(documents, "Gateway"))
        self.assertFalse([doc for doc in resources(documents, "ConfigMap")
                           if doc["metadata"]["name"].endswith("-options")])
        routes = resources(documents, "HTTPRoute")
        self.assertEqual(len(routes), 4)
        for route in routes:
            for parent in route["spec"]["parentRefs"]:
                self.assertEqual(parent["name"], "elektraweb-gateway")
                self.assertEqual(parent["namespace"], "default")
        worker = named(documents, "HTTPRoute", "nodejs-http")
        self.assertEqual(
            [parent["sectionName"] for parent in worker["spec"]["parentRefs"]],
            ["https-personel-worker"],
        )
        self.assertEqual(
            named(documents, "HTTPRoute", "angus")
            ["spec"]["parentRefs"][0]["sectionName"], "https-personel-angus")
        self.assertEqual(
            named(documents, "HTTPRoute", "reportingcore")
            ["spec"]["parentRefs"][0]["sectionName"], "https-personel-reporting")
        redirect = named(documents, "HTTPRoute", "elektraweb-gateway-https-redirect")
        self.assertEqual(redirect["spec"]["parentRefs"][0]["sectionName"], "http")
        # file-uploader erisimi personel namespace'inden gelir
        grant = named(documents, "ReferenceGrant", "file-uploader")
        self.assertEqual(grant["spec"]["from"][0]["namespace"], "personel")
        # sertifikalar gateway namespace'inde personel- onekiyle olusur
        values["worker"] = {"sslClusterIssuer": "letsencrypt-prod"}
        values["angus"] = {"sslClusterIssuer": "letsencrypt-prod"}
        documents = render(values)
        certificates = resources(documents, "Certificate")
        self.assertEqual(len(certificates), 2)
        for cert in certificates:
            self.assertEqual(cert["metadata"]["namespace"], "default")
            self.assertTrue(cert["metadata"]["name"].startswith("personel-"))
        by_secret = {cert["spec"]["secretName"]: cert for cert in certificates}
        self.assertIn("personelapi", by_secret["nodejs3013-cert"]["spec"]["dnsNames"])
        self.assertIn("personel", by_secret["personel-cert"]["spec"]["dnsNames"])

    def test_wildcard_attach_mode_uses_shared_https_listener(self):
        values = {
            "worker": {"host": "ikapi.otel.example.com",
                       "sslClusterIssuer": "letsencrypt-prod"},
            "angus": {"host": "ik.otel.example.com"},
            "reporting": {"host": "ikreport.baska.example.com"},
            "istio": {"gateway": {
                "create": False, "name": "elektraweb-gateway",
                "namespace": "default",
                "wildcard": {"enabled": True, "host": "*.otel.example.com"},
            }},
        }
        documents = render(values)
        self.assertFalse(resources(documents, "Gateway"))
        for name in ("nodejs-http", "angus"):
            parents = named(documents, "HTTPRoute", name)["spec"]["parentRefs"]
            self.assertEqual([parent["sectionName"] for parent in parents], ["https"])
            self.assertEqual(parents[0]["namespace"], "default")
        # wildcard'a uymayan host personel listener'inda kalir
        self.assertEqual(
            named(documents, "HTTPRoute", "reportingcore")
            ["spec"]["parentRefs"][0]["sectionName"], "https-personel-reporting")
        # wildcard secret elektraweb tarafinda: paylasan host icin Certificate yok
        self.assertFalse(resources(documents, "Certificate"))

    def test_wildcard_own_gateway_shares_one_https_listener(self):
        values = {
            "worker": {"host": "ikapi.otel.example.com"},
            "angus": {"host": "ik.otel.example.com"},
            "reporting": {"host": "ikreport.otel.example.com"},
            "istio": {"gateway": {"wildcard": {
                "enabled": True, "host": "*.otel.example.com",
                "tlsSecretName": "wildcard-otel-cert",
            }}},
        }
        documents = render(values)
        gateway = resources(documents, "Gateway")[0]
        listeners = {item["name"]: item for item in gateway["spec"]["listeners"]}
        self.assertEqual(sorted(listeners), ["http", "https"])
        self.assertEqual(listeners["https"]["hostname"], "*.otel.example.com")
        self.assertEqual(listeners["https"]["tls"]["certificateRefs"][0]["name"],
                         "wildcard-otel-cert")
        self.assertEqual(listeners["https"]["allowedRoutes"]["namespaces"]["from"],
                         "Same")
        for name in ("nodejs-http", "angus", "reportingcore"):
            self.assertEqual(
                named(documents, "HTTPRoute", name)
                ["spec"]["parentRefs"][0]["sectionName"], "https")

    def test_invalid_settings_fail_with_explanation(self):
        cases = [
            ({"istio": {"gateway": {"replicas": 0}}}, "must be at least 1"),
            ({"istio": {"gateway": {
                "replicas": 2, "nodeSelector": {"kubernetes.io/hostname": "hotel-01"},
            }}}, "one gateway per node"),
            ({"istio": {"gateway": {"hostNetwork": False, "replicas": 0}}},
             "must be at least 1"),
            ({"istio": {"gateway": {"serviceType": "ExternalName"}}},
             "serviceType must be"),
            ({"angus": {"host": "personelapi"}}, "configured more than once"),
            ({"worker": {"host": ""}}, "worker.host is required"),
            ({"istio": {"gateway": {"create": False}}},
             "istio.gateway.namespace is required"),
            ({
                "worker": {"tlsSecretName": "shared", "sslIssuer": "one"},
                "angus": {"tlsSecretName": "shared", "sslIssuer": "two"},
            }, "cannot use different certificate issuers"),
            ({"istio": {"gateway": {"wildcard": {"enabled": True}}}},
             "istio.gateway.wildcard.host is required"),
            ({"worker": {"host": "ikapi.otel.example.com"},
              "istio": {"gateway": {"wildcard": {
                  "enabled": True, "host": "*.otel.example.com"}}}},
             "istio.gateway.wildcard.tlsSecretName is required"),
            ({"istio": {"gateway": {"wildcard": {
                "enabled": True, "host": "*.otel.example.com",
                "tlsSecretName": "x"}}}}, "matches no configured host"),
        ]
        for values, message in cases:
            with self.subTest(values=values):
                with self.assertRaises(subprocess.CalledProcessError) as error:
                    render(values)
                self.assertIn(message, error.exception.stderr)

    def test_unsupported_kubernetes_fails_before_install(self):
        with self.assertRaises(subprocess.CalledProcessError) as error:
            render(kube_version="1.27.0")
        self.assertIn("kubeVersion", error.exception.stderr)

    def test_personel_publish_defines_sqlcmd_variables(self):
        documents = render({
            "dbNames": {"DDLEVENTS": "hotel-ddlevents"},
        })
        job = named(documents, "Job", "sql-create-personel")
        args = job["spec"]["template"]["spec"]["containers"][0]["args"]
        self.assertIn("/Variables:DDLEVENTS=hotel-ddlevents", args)
        self.assertIn("/Variables:master=master", args)
        self.assertIn("/Variables:msdb=msdb", args)


if __name__ == "__main__":
    unittest.main()
