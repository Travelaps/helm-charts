import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


CHART = Path(__file__).resolve().parents[1]
HELM = os.environ.get("HELM_BIN") or shutil.which("helm")


def render(values=None, namespace="hotel", kube_version="1.35.0"):
    if not HELM:
        raise RuntimeError("Install Helm or set HELM_BIN to the Helm executable")
    with tempfile.TemporaryDirectory() as directory:
        overrides = Path(directory) / "values.yaml"
        overrides.write_text(yaml.safe_dump(values or {}), encoding="utf-8")
        result = subprocess.run(
            [
                HELM, "template", "elektraweb", str(CHART),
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


def all_features():
    return {
        "fileUploader": {"install": True},
        "onlineBooking": {"install": True},
        "callcenterintegration": {"install": True},
        "dashboardAccess": {"gateway": {"enabled": True}},
        **pos_services(),
    }


POS_SERVICES = ("posApi", "posWebSocket", "nams", "eInvoice", "smartMenu")


def pos_services():
    return {key: {"install": True} for key in POS_SERVICES}


def container_env(deployment):
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    return {item["name"]: item["value"] for item in container.get("env", [])}


class GatewayTests(unittest.TestCase):
    def assert_routing_contract(self, documents, namespace="hotel"):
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
                    if backend["name"] == "kubernetes-dashboard":
                        continue  # Optional backend supplied by the cluster.
                    service = services[
                        (backend.get("namespace", namespace), backend["name"])
                    ]
                    self.assertIn(
                        backend["port"],
                        [port["port"] for port in service["spec"]["ports"]],
                    )
        self.assertFalse(resources(documents, "Ingress"))
        self.assertFalse(resources(documents, "VirtualService"))

    def test_default_local_gateway(self):
        documents = render()
        self.assert_routing_contract(documents)
        self.assertEqual(len(resources(documents, "HTTPRoute")), 5)
        self.assertFalse(resources(documents, "Certificate"))
        gateway = named(documents, "Gateway", "elektraweb-gateway")
        self.assertEqual(
            gateway["metadata"]["annotations"]["networking.istio.io/service-type"],
            "ClusterIP",
        )
        options = named(documents, "ConfigMap", "elektraweb-gateway-options")["data"]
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
        self.assertNotIn("horizontalPodAutoscaler", options)

    def test_all_features_share_one_gateway(self):
        documents = render(all_features())
        self.assert_routing_contract(documents)
        self.assertEqual(len(resources(documents, "HTTPRoute")), 13)
        gateway = resources(documents, "Gateway")[0]
        self.assertEqual(len(gateway["spec"]["listeners"]), 13)
        callcenter = named(documents, "HTTPRoute", "call-center-integration")
        rule = callcenter["spec"]["rules"][0]
        self.assertEqual(rule["timeouts"]["request"], "3600s")
        self.assertEqual(rule["filters"][0]["type"], "CORS")
        self.assertEqual(rule["filters"][0]["cors"]["maxAge"], 600)

    def test_files_route_is_optional_and_more_specific(self):
        route = named(render(), "HTTPRoute", "nodejs-http")
        self.assertEqual(len(route["spec"]["rules"]), 1)
        documents = render({"fileUploader": {"install": True}})
        route = named(documents, "HTTPRoute", "nodejs-http")
        files, catch_all = route["spec"]["rules"]
        self.assertEqual(files["matches"][0]["path"], {
            "type": "PathPrefix", "value": "/files",
        })
        self.assertEqual(files["backendRefs"], [{"name": "file-uploader", "port": 80}])
        self.assertEqual(files["timeouts"]["request"], "600s")
        cors = files["filters"][0]["cors"]
        self.assertEqual(cors["maxAge"], 86400)
        self.assertIn("Authorization", cors["allowHeaders"])
        self.assertIn("PUT", cors["allowMethods"])
        self.assertEqual(catch_all["backendRefs"], [{"name": "nodejs-http", "port": 8080}])
        self.assertEqual(catch_all["timeouts"]["request"], "600s")

    def test_http_redirect_and_plain_http_mode(self):
        documents = render()
        redirect = named(documents, "HTTPRoute", "elektraweb-gateway-https-redirect")
        self.assertEqual(redirect["spec"]["parentRefs"][0]["sectionName"], "http")
        self.assertEqual(redirect["spec"]["rules"][0]["filters"][0], {
            "type": "RequestRedirect",
            "requestRedirect": {"scheme": "https", "port": 443, "statusCode": 301},
        })
        documents = render({"istio": {"httpsRedirect": False}})
        self.assert_routing_contract(documents)
        self.assertEqual(len(resources(documents, "HTTPRoute")), 4)
        for route in resources(documents, "HTTPRoute"):
            self.assertEqual(
                [parent["sectionName"] for parent in route["spec"]["parentRefs"]],
                ["https-" + {
                    "nodejs-http": "worker", "angus": "angus",
                    "pos-ng11": "pos", "reportingcore": "reporting",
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
        options = named(documents, "ConfigMap", "elektraweb-gateway-options")["data"]
        deployment = yaml.safe_load(options["deployment"])["spec"]
        self.assertEqual(deployment["replicas"], 2)
        self.assertNotIn("strategy", deployment)
        self.assertEqual(deployment["template"]["spec"], {"hostNetwork": False})
        self.assertNotIn("horizontalPodAutoscaler", options)

    def test_custom_name_namespace_and_node(self):
        documents = render({"istio": {"gateway": {
            "name": "hotel-edge", "nodeSelector": {"kubernetes.io/hostname": "hotel-01"},
        }}}, namespace="custom")
        self.assert_routing_contract(documents, namespace="custom")
        gateway = named(documents, "Gateway", "hotel-edge")
        self.assertEqual(
            gateway["spec"]["infrastructure"]["parametersRef"]["name"],
            "hotel-edge-options",
        )
        options = named(documents, "ConfigMap", "hotel-edge-options")["data"]
        pod = yaml.safe_load(options["deployment"])["spec"]["template"]["spec"]
        self.assertEqual(pod["nodeSelector"], {"kubernetes.io/hostname": "hotel-01"})

    def test_certificates_match_every_tls_listener(self):
        values = all_features()
        for key in ("worker", "angus", "pos", "reporting", "onlineBooking",
                    "callcenterintegration") + POS_SERVICES:
            values.setdefault(key, {})["sslClusterIssuer"] = "letsencrypt-prod"
        values["dashboardAccess"]["gateway"]["sslIssuer"] = "internal-ca"
        values["posWebSocket"]["extraHosts"] = ["posws"]
        documents = render(values)
        self.assert_routing_contract(documents)
        certificates = resources(documents, "Certificate")
        self.assertEqual(len(certificates), 12)
        by_secret = {cert["spec"]["secretName"]: cert for cert in certificates}
        gateway = resources(documents, "Gateway")[0]
        for listener in gateway["spec"]["listeners"]:
            if listener["protocol"] != "HTTPS":
                continue
            cert = by_secret[listener["tls"]["certificateRefs"][0]["name"]]
            self.assertIn(listener["hostname"], cert["spec"]["dnsNames"])
            self.assertEqual(cert["metadata"]["namespace"], "hotel")
        dashboard = named(documents, "Certificate", "dashboard-cert")
        self.assertEqual(dashboard["spec"]["issuerRef"], {
            "name": "internal-ca", "kind": "Issuer",
        })

    def test_shared_certificate_combines_hostnames(self):
        values = {
            "worker": {"tlsSecretName": "shared", "sslClusterIssuer": "prod"},
            "angus": {"tlsSecretName": "shared", "sslClusterIssuer": "prod"},
        }
        certificates = resources(render(values), "Certificate")
        self.assertEqual(len(certificates), 1)
        self.assertEqual(certificates[0]["spec"]["dnsNames"], ["nodejs4001", "elektraweb"])

    def test_dashboard_cross_namespace_permissions_and_backend_tls(self):
        documents = render({"dashboardAccess": {"gateway": {"enabled": True}}})
        grant = named(documents, "ReferenceGrant", "kubernetes-dashboard")
        self.assertEqual(grant["metadata"]["namespace"], "kube-system")
        self.assertEqual(grant["spec"]["from"], [{
            "group": "gateway.networking.k8s.io", "kind": "HTTPRoute",
            "namespace": "hotel",
        }])
        self.assertEqual(grant["spec"]["to"], [{
            "group": "", "kind": "Service", "name": "kubernetes-dashboard",
        }])
        route = named(documents, "HTTPRoute", "kubernetes-dashboard")
        self.assertEqual(route["spec"]["rules"][0]["backendRefs"], [{
            "name": "kubernetes-dashboard", "namespace": "kube-system", "port": 443,
        }])
        tls = named(documents, "DestinationRule", "kubernetes-dashboard")
        self.assertEqual(tls["metadata"]["namespace"], "hotel")
        self.assertEqual(tls["spec"]["host"],
                         "kubernetes-dashboard.kube-system.svc.cluster.local")
        self.assertEqual(tls["spec"]["trafficPolicy"]["tls"]["mode"], "SIMPLE")

    def test_dashboard_same_namespace_needs_no_grant(self):
        documents = render({
            "dashboard": {"namespace": "hotel"},
            "dashboardAccess": {"gateway": {"enabled": True}},
        })
        self.assertFalse(resources(documents, "ReferenceGrant"))
        self.assert_routing_contract(documents)

    def test_disabled_gateway_emits_no_edge_resources(self):
        values = all_features()
        values["istio"] = {"enabled": False}
        documents = render(values)
        for kind in ("Gateway", "HTTPRoute", "Certificate", "ReferenceGrant",
                     "DestinationRule", "VirtualService", "Ingress"):
            self.assertFalse(resources(documents, kind))
        self.assertTrue(resources(documents, "Deployment"))

    def test_disabled_optional_services_have_no_routes_or_listeners(self):
        documents = render({
            "angus": {"install": False}, "pos": {"install": False},
            "reporting": {"install": False},
        })
        self.assertEqual(len(resources(documents, "HTTPRoute")), 2)
        gateway = resources(documents, "Gateway")[0]
        self.assertEqual(
            [item["name"] for item in gateway["spec"]["listeners"]],
            ["http", "https-worker"],
        )

    def test_invalid_settings_fail_with_explanation(self):
        cases = [
            ({"istio": {"gateway": {"replicas": 2}}}, "must be 1 with hostNetwork"),
            ({"istio": {"gateway": {"replicas": 0}}}, "must be 1 with hostNetwork"),
            ({"istio": {"gateway": {"hostNetwork": False, "replicas": 0}}},
             "must be at least 1"),
            ({"istio": {"gateway": {"serviceType": "ExternalName"}}},
             "serviceType must be"),
            ({"angus": {"host": "nodejs4001"}}, "configured more than once"),
            ({"worker": {"host": ""}}, "worker.host is required"),
            ({
                "worker": {"tlsSecretName": "shared", "sslIssuer": "one"},
                "angus": {"tlsSecretName": "shared", "sslIssuer": "two"},
            }, "cannot use different certificate issuers"),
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

    def test_emds_logs_publish_defines_sqlcmd_variables(self):
        documents = render({
            "dbNames": {"DDLEVENTS": "hotel-ddlevents"},
        })
        job = named(documents, "Job", "sql-create-emds-logs")
        args = job["spec"]["template"]["spec"]["containers"][0]["args"]
        self.assertIn("/Variables:DDLEVENTS=hotel-ddlevents", args)
        self.assertIn("/Variables:LOGSERVER=LOGSERVER", args)
        self.assertIn("/Variables:master=master", args)
        self.assertIn("/Variables:msdb=msdb", args)

    def test_pos_services_are_optional(self):
        documents = render()
        names = {doc["metadata"]["name"] for doc in resources(documents, "Deployment")}
        for name in ("pos-nodejs", "pos-web-socket", "night-audit-mail-service",
                     "einvoice-integrator", "pos-booking"):
            self.assertNotIn(name, names)

    def test_release_without_pos_service_keys_still_renders(self):
        # `helm upgrade --reuse-values` keeps the old chart's defaults, so an
        # existing release may have none of the new keys at all.
        missing = {key: None for key in POS_SERVICES}
        documents = render(missing)
        self.assert_routing_contract(documents)
        self.assertEqual(len(resources(documents, "HTTPRoute")), 5)
        documents = render({**missing, "posApi": {
            "install": True, "image": "pos-nodejs:v1",
        }, "smartMenu": {"install": True, "image": "pos-booking:v1", "host": "menu"}})
        parameters = named(documents, "ConfigMap", "parameters-json")
        self.assertEqual(yaml.safe_load(parameters["data"]["parameters.json"])["wsUrl"],
                         "https://poswssvc")

    def test_pos_services_defaults_point_at_this_release(self):
        documents = render(pos_services())
        self.assert_routing_contract(documents)
        expected = {
            "pos-nodejs": ("posapi", 8000),
            "pos-web-socket": ("poswssvc", 8000),
            "night-audit-mail-service": ("nams", 1337),
            "einvoice-integrator": ("e-invoice-integrator", 8000),
            "pos-booking": ("menu", 8080),
        }
        for name, (host, port) in expected.items():
            with self.subTest(name=name):
                deployment = named(documents, "Deployment", name)
                pod = deployment["spec"]["template"]["spec"]
                self.assertEqual(deployment["spec"]["replicas"], 1)
                self.assertEqual(pod["imagePullSecrets"], [{"name": "regcred"}])
                container = pod["containers"][0]
                self.assertEqual(container["ports"][0]["containerPort"], port)
                self.assertEqual(container["readinessProbe"]["httpGet"]["path"], "/")
                route = named(documents, "HTTPRoute", name)
                self.assertEqual(route["spec"]["hostnames"], [host])
                self.assertEqual(route["spec"]["rules"][0]["backendRefs"],
                                 [{"name": name, "port": port}])

        api = container_env(named(documents, "Deployment", "pos-nodejs"))
        self.assertEqual(api["APIURL"], "https://nodejs4001/")
        self.assertEqual(api["CORS_ORIGINS"],
                         "https://elektrawebpos,https://elektraweb,https://menu")
        self.assertEqual(api["PRINTER_REMOTE_WSV1_URL"], "http://pos-web-socket:8000")
        self.assertEqual(container_env(named(documents, "Deployment", "pos-web-socket")),
                         {"APIURL": "https://nodejs4001", "PORT": "8000"})
        einvoice = container_env(named(documents, "Deployment", "einvoice-integrator"))
        self.assertEqual(einvoice["APIURL"], "https://nodejs4001")
        self.assertEqual((einvoice["REDISURL"], einvoice["REDISPORT"]), ("redis", "6379"))
        self.assertEqual(einvoice["DISABLEIMPORTRECIPIENTLIST"], "true")

        nams = named(documents, "Deployment", "night-audit-mail-service")
        self.assertEqual(container_env(nams)["APIURL"], "https://nodejs4001/")
        pod = nams["spec"]["template"]["spec"]
        self.assertEqual(pod["volumes"], [{
            "name": "dshm", "emptyDir": {"medium": "Memory", "sizeLimit": "512Mi"},
        }])
        self.assertEqual(pod["containers"][0]["volumeMounts"],
                         [{"name": "dshm", "mountPath": "/dev/shm"}])
        timeouts = named(documents, "HTTPRoute", "night-audit-mail-service")
        self.assertEqual(timeouts["spec"]["rules"][0]["timeouts"]["request"], "3600s")

        # Same shape as the parameters-json ConfigMap on Elektra-Kubernetes,
        # plus smartMenuWsUrl, which newer PosBooking builds read.
        parameters = named(documents, "ConfigMap", "parameters-json")
        self.assertEqual(yaml.safe_load(parameters["data"]["parameters.json"]), {
            "wsUrl": "https://poswssvc",
            "wss": "wss://poswssvc",
            "hotelEndPoint": "https://nodejs4001",
            "serviceUrl": "https://posapi",
            "smartMenuWsUrl": "wss://posapi",
        })
        volume = named(documents, "Deployment", "pos-booking")["spec"]["template"]["spec"][
            "volumes"][0]
        self.assertEqual(volume["configMap"]["name"], "parameters-json")
        mount = named(documents, "Deployment", "pos-booking")["spec"]["template"]["spec"][
            "containers"][0]["volumeMounts"][0]
        self.assertEqual(mount["mountPath"],
                         "/usr/share/nginx/html/app/assets/parameters.json")
        self.assertEqual(mount["subPath"], "parameters.json")

    def test_pos_web_socket_extra_hosts_share_one_route(self):
        documents = render({"posWebSocket": {
            "install": True, "host": "poswssvc.example.com",
            "extraHosts": ["posws.example.com"],
        }})
        self.assert_routing_contract(documents)
        gateway = resources(documents, "Gateway")[0]
        listeners = {item["name"]: item.get("hostname")
                     for item in gateway["spec"]["listeners"]}
        self.assertEqual(listeners["https-pos-ws"], "poswssvc.example.com")
        self.assertEqual(listeners["https-pos-ws-1"], "posws.example.com")
        route = named(documents, "HTTPRoute", "pos-web-socket")
        self.assertEqual([p["sectionName"] for p in route["spec"]["parentRefs"]],
                         ["https-pos-ws", "https-pos-ws-1"])
        self.assertEqual(route["spec"]["hostnames"],
                         ["poswssvc.example.com", "posws.example.com"])
        self.assertNotIn("timeouts", route["spec"]["rules"][0])
        redirect = named(documents, "HTTPRoute", "elektraweb-gateway-https-redirect")
        self.assertIn("posws.example.com", redirect["spec"]["hostnames"])

    def test_env_overrides_secret_env_and_existing_secret(self):
        documents = render({"posApi": {
            "install": True,
            "env": {"APIURL": "https://custom/", "ISLOCAL": "1"},
            "secretEnv": {"JWT_SECRET": "jwt", "CORS_ORIGINS": "https://x"},
            "existingSecret": "pos-nodejs-extra",
        }})
        deployment = named(documents, "Deployment", "pos-nodejs")
        env = container_env(deployment)
        self.assertEqual(env["APIURL"], "https://custom/")
        self.assertEqual(env["ISLOCAL"], "1")
        self.assertNotIn("CORS_ORIGINS", env)  # moved to the Secret
        self.assertNotIn("JWT_SECRET", env)
        secret = named(documents, "Secret", "pos-nodejs-env")
        self.assertEqual(secret["stringData"],
                         {"JWT_SECRET": "jwt", "CORS_ORIGINS": "https://x"})
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["envFrom"], [
            {"secretRef": {"name": "pos-nodejs-env"}},
            {"secretRef": {"name": "pos-nodejs-extra"}},
        ])
        before = render({"posApi": {"install": True, "secretEnv": {"JWT_SECRET": "a"}}})
        after = render({"posApi": {"install": True, "secretEnv": {"JWT_SECRET": "b"}}})
        checksum = lambda docs: named(docs, "Deployment", "pos-nodejs")["spec"][
            "template"]["metadata"]["annotations"]["checksum/config"]
        self.assertNotEqual(checksum(before), checksum(after))

    def test_einvoice_cors_defaults_to_angus_host(self):
        route = named(render({"eInvoice": {"install": True}}),
                      "HTTPRoute", "einvoice-integrator")
        cors = route["spec"]["rules"][0]["filters"][0]
        self.assertEqual(cors["type"], "CORS")
        self.assertEqual(cors["cors"]["allowOrigins"], ["https://elektraweb"])
        self.assertIn("Authorization", cors["cors"]["allowHeaders"])
        route = named(render({"eInvoice": {
            "install": True, "corsOrigins": ["https://a.example", "https://b.example"],
        }}), "HTTPRoute", "einvoice-integrator")
        self.assertEqual(route["spec"]["rules"][0]["filters"][0]["cors"]["allowOrigins"],
                         ["https://a.example", "https://b.example"])

    def test_pos_services_invalid_settings_fail_with_explanation(self):
        cases = [
            ({"posWebSocket": {"install": True, "extraHosts": ["elektraweb"]}},
             "configured more than once"),
            ({"posApi": {"install": True, "image": ""}}, "posApi.image is required"),
            ({"smartMenu": {"install": True, "host": ""}}, "smart-menu.host is required"),
        ]
        for values, message in cases:
            with self.subTest(values=values):
                with self.assertRaises(subprocess.CalledProcessError) as error:
                    render(values)
                self.assertIn(message, error.exception.stderr)


if __name__ == "__main__":
    unittest.main()
