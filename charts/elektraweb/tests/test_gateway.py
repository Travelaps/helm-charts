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
    }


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
                # HTTPS listener'lar yalnizca elektraweb'in kendi route'larini
                # alir; http listener'i personel attach modunda All olabilir.
                self.assertIn(
                    listener["allowedRoutes"]["namespaces"]["from"],
                    ["Same", "All"] if listener["protocol"] == "HTTP" else ["Same"],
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
        self.assertNotIn("affinity", pod)
        self.assertNotIn("horizontalPodAutoscaler", options)

    def test_multi_node_host_network_runs_one_gateway_per_node(self):
        documents = render({"istio": {"gateway": {"name": "hotel-edge", "replicas": 2}}})
        self.assert_routing_contract(documents)
        options = named(documents, "ConfigMap", "hotel-edge-options")["data"]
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
                    "gateway.networking.k8s.io/gateway-name": "hotel-edge",
                }},
            }],
        }})
        security = pod["containers"][0]["securityContext"]
        self.assertIs(security["privileged"], False)
        self.assertEqual(security["capabilities"]["add"], ["NET_BIND_SERVICE"])

    def test_all_features_share_one_gateway(self):
        documents = render(all_features())
        self.assert_routing_contract(documents)
        self.assertEqual(len(resources(documents, "HTTPRoute")), 8)
        gateway = resources(documents, "Gateway")[0]
        self.assertEqual(len(gateway["spec"]["listeners"]), 8)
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
                    "callcenterintegration"):
            values.setdefault(key, {})["sslClusterIssuer"] = "letsencrypt-prod"
        values["dashboardAccess"]["gateway"]["sslIssuer"] = "internal-ca"
        documents = render(values)
        self.assert_routing_contract(documents)
        certificates = resources(documents, "Certificate")
        self.assertEqual(len(certificates), 7)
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

    def test_personel_listeners_share_the_gateway(self):
        documents = render()
        gateway = resources(documents, "Gateway")[0]
        self.assertFalse([item for item in gateway["spec"]["listeners"]
                          if item["name"].startswith("https-personel-")])
        self.assertEqual(
            gateway["spec"]["listeners"][0]["allowedRoutes"]["namespaces"]["from"],
            "Same",
        )
        documents = render({"istio": {"gateway": {"personel": {"enabled": True}}}})
        self.assert_routing_contract(documents)
        gateway = resources(documents, "Gateway")[0]
        listeners = {item["name"]: item for item in gateway["spec"]["listeners"]}
        self.assertEqual(listeners["http"]["allowedRoutes"]["namespaces"]["from"], "All")
        for name in ("https-personel-worker", "https-personel-angus",
                     "https-personel-reporting"):
            listener = listeners[name]
            self.assertEqual(listener["port"], 443)
            self.assertEqual(listener["protocol"], "HTTPS")
            self.assertEqual(listener["tls"]["mode"], "Terminate")
            self.assertEqual(listener["allowedRoutes"]["namespaces"]["from"], "All")
        self.assertEqual(listeners["https-personel-worker"]["hostname"], "personelapi")
        self.assertEqual(listeners["https-personel-worker"]["tls"]
                         ["certificateRefs"][0]["name"], "nodejs3013-cert")
        self.assertEqual(listeners["https-personel-angus"]["hostname"], "personel")
        self.assertEqual(listeners["https-personel-angus"]["tls"]
                         ["certificateRefs"][0]["name"], "personel-cert")
        self.assertEqual(listeners["https-personel-reporting"]["hostname"],
                         "personelreport")
        self.assertEqual(listeners["https-personel-reporting"]["tls"]
                         ["certificateRefs"][0]["name"], "personelreport-cert")
        # elektraweb kendi route'larini personel listener'larina baglamaz ve
        # personel sertifikalarini uretmez (personel chart'inin sorumlulugu)
        for route in resources(documents, "HTTPRoute"):
            for parent in route["spec"]["parentRefs"]:
                self.assertFalse(parent["sectionName"].startswith("https-personel-"))
        self.assertFalse([cert for cert in resources(documents, "Certificate")
                          if cert["metadata"]["name"].startswith("personel-")])

    def test_wildcard_hosts_share_one_https_listener(self):
        # Ayni wildcard sertifikayi kullanan hostlar tek listener'da toplanir;
        # host basina listener HTTP/2 baglanti paylasiminda 404 uretir.
        values = {
            "worker": {"host": "api.otel.example.com", "sslClusterIssuer": "prod"},
            "angus": {"host": "app.otel.example.com"},
            "pos": {"host": "pos.otel.example.com"},
            "reporting": {"host": "report.baska.example.com",
                          "tlsSecretName": "report-cert",
                          "sslClusterIssuer": "prod"},
            "istio": {"gateway": {"wildcard": {
                "enabled": True, "host": "*.otel.example.com",
                "tlsSecretName": "wildcard-otel-cert",
            }}},
        }
        documents = render(values)
        gateway = resources(documents, "Gateway")[0]
        listeners = {item["name"]: item for item in gateway["spec"]["listeners"]}
        self.assertEqual(sorted(listeners), ["http", "https", "https-reporting"])
        shared = listeners["https"]
        self.assertEqual(shared["hostname"], "*.otel.example.com")
        self.assertEqual(shared["port"], 443)
        self.assertEqual(shared["protocol"], "HTTPS")
        self.assertEqual(shared["tls"]["mode"], "Terminate")
        self.assertEqual(shared["tls"]["certificateRefs"][0]["name"],
                         "wildcard-otel-cert")
        self.assertEqual(shared["allowedRoutes"]["namespaces"]["from"], "Same")
        for name in ("nodejs-http", "angus", "pos-ng11"):
            self.assertEqual(
                [parent["sectionName"] for parent in
                 named(documents, "HTTPRoute", name)["spec"]["parentRefs"]],
                ["https"],
            )
        # wildcard'a uymayan host kendi listener'inda ve sertifikasinda kalir
        self.assertEqual(listeners["https-reporting"]["hostname"],
                         "report.baska.example.com")
        self.assertEqual(
            named(documents, "HTTPRoute", "reportingcore")
            ["spec"]["parentRefs"][0]["sectionName"], "https-reporting")
        # wildcard secret disaridan gelir: paylasan hostlar icin Certificate yok
        certificates = resources(documents, "Certificate")
        self.assertEqual([cert["spec"]["secretName"] for cert in certificates],
                         ["report-cert"])
        redirect = named(documents, "HTTPRoute", "elektraweb-gateway-https-redirect")
        self.assertEqual(redirect["spec"]["parentRefs"][0]["sectionName"], "http")
        self.assertIn("api.otel.example.com", redirect["spec"]["hostnames"])

    def test_wildcard_only_matches_one_label(self):
        values = {
            "worker": {"host": "api.otel.example.com"},
            "angus": {"host": "a.b.otel.example.com"},
            "pos": {"host": "otel.example.com"},
            "istio": {"gateway": {"wildcard": {
                "enabled": True, "host": "*.otel.example.com",
                "tlsSecretName": "wildcard-otel-cert",
            }}},
        }
        gateway = resources(render(values), "Gateway")[0]
        names = [item["name"] for item in gateway["spec"]["listeners"]]
        self.assertIn("https", names)
        self.assertNotIn("https-worker", names)
        self.assertIn("https-angus", names)
        self.assertIn("https-pos", names)

    def test_wildcard_listener_serves_personel_hosts(self):
        values = {
            "worker": {"host": "api.otel.example.com"},
            "istio": {"gateway": {
                "wildcard": {"enabled": True, "host": "*.otel.example.com",
                             "tlsSecretName": "wildcard-otel-cert"},
                "personel": {"enabled": True, "listeners": [
                    # wildcard'a giren host icin tlsSecretName gerekmez
                    {"service": "worker", "host": "ikapi.otel.example.com"},
                    {"service": "angus", "host": "ik.baska.example.com",
                     "tlsSecretName": "ik-cert"},
                ]},
            }},
        }
        gateway = resources(render(values), "Gateway")[0]
        listeners = {item["name"]: item for item in gateway["spec"]["listeners"]}
        self.assertNotIn("https-personel-worker", listeners)
        self.assertEqual(listeners["https"]["allowedRoutes"]["namespaces"]["from"],
                         "All")
        self.assertEqual(listeners["https-personel-angus"]["hostname"],
                         "ik.baska.example.com")
        self.assertEqual(listeners["https-personel-angus"]["tls"]
                         ["certificateRefs"][0]["name"], "ik-cert")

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
            ({"angus": {"host": "nodejs4001"}}, "configured more than once"),
            ({"worker": {"host": ""}}, "worker.host is required"),
            ({"istio": {"gateway": {"personel": {
                "enabled": True,
                "listeners": [{"service": "worker", "host": "nodejs4001",
                               "tlsSecretName": "x"}],
            }}}}, "configured more than once"),
            ({"istio": {"gateway": {"personel": {
                "enabled": True,
                "listeners": [{"service": "worker", "host": "a",
                               "tlsSecretName": "x"},
                              {"service": "worker", "host": "b",
                               "tlsSecretName": "y"}],
            }}}}, "configured more than once"),
            ({"istio": {"gateway": {"personel": {
                "enabled": True, "listeners": [{"service": "worker",
                                                "tlsSecretName": "x"}],
            }}}}, "listeners.host is required"),
            ({"istio": {"gateway": {"personel": {
                "enabled": True, "listeners": []},
            }}}, "must have at least one entry"),
            ({
                "worker": {"tlsSecretName": "shared", "sslIssuer": "one"},
                "angus": {"tlsSecretName": "shared", "sslIssuer": "two"},
            }, "cannot use different certificate issuers"),
            ({"istio": {"gateway": {"wildcard": {"enabled": True}}}},
             "istio.gateway.wildcard.host is required"),
            ({"istio": {"gateway": {"wildcard": {
                "enabled": True, "host": "otel.example.com",
                "tlsSecretName": "x"}}}}, "must look like *.otel.example.com"),
            ({"worker": {"host": "api.otel.example.com"},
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

    def test_ersdeveloper_and_emds_publish_define_every_dacpac_variable(self):
        # elektrawebdb v2.0.x dacpac'lari PERSONEL (ERSDEVELOPER) ile
        # YDK24 / S02_EMDS (EMDS) degiskenlerini bekler; tanimsiz kalan degisken
        # bos ada acilir ve publish "Msg 1038" ile durur.
        documents = render()
        args = named(documents, "Job", "sql-create-ersdeveloper")[
            "spec"]["template"]["spec"]["containers"][0]["args"]
        for variable in ("EMDS=EMDS", "DDLEVENTS=DDLEVENTS", "PERSONEL=PERSONEL"):
            self.assertIn("/Variables:" + variable, args)
        args = named(documents, "Job", "sql-create-emds")[
            "spec"]["template"]["spec"]["containers"][0]["args"]
        for variable in ("YDK24=YDK24", "S02_EMDS=S02_EMDS"):
            self.assertIn("/Variables:" + variable, args)

        documents = render({"dbNames": {"PERSONEL": "hotel-personel"}})
        args = named(documents, "Job", "sql-create-ersdeveloper")[
            "spec"]["template"]["spec"]["containers"][0]["args"]
        self.assertIn("/Variables:PERSONEL=hotel-personel", args)


    def test_worker_redis_is_a_url_and_reporting_gets_the_api_endpoint(self):
        # nodejs-worker v694+ redis ayarini adres olarak bekler ({"host": ...}
        # nesnesi "TypeError: Invalid URL" ile pod'u dusurur); guncel
        # reportingfull image'i DS_endpointUrl olmadan acilmaz.
        import json
        documents = render({"worker": {"host": "api.otel.example.com"}})
        config = json.loads(next(iter(
            named(documents, "ConfigMap", "worker-config")["data"].values())))
        self.assertEqual(config["redis"], "redis://redis:6379")
        env = {item["name"]: item["value"] for item in named(
            documents, "Deployment", "reportingcore")[
            "spec"]["template"]["spec"]["containers"][0]["env"]}
        self.assertEqual(env["DS_endpointUrl"], "https://api.otel.example.com")

        documents = render({"worker": {"config": {"redis": {"host": "redis"}}}})
        config = json.loads(next(iter(
            named(documents, "ConfigMap", "worker-config")["data"].values())))
        self.assertEqual(config["redis"], {"host": "redis"})

    def test_static_definitions_bypass_master_trigger_and_hotel_is_optional(self):
        # TRG_EMDS_MASTER dogrudan HOTEL INSERT'ini reddeder ve batch'i geri
        # alir; gecici tablo olmadan sabitler de yazilmaz. hotel.install
        # false iken ornek otel kaydi eklenmemeli.
        def script(values=None):
            args = named(render(values), "Job",
                         "sql-insert-hotel-and-static-definitions")[
                "spec"]["template"]["spec"]["containers"][0]["args"]
            self.assertIn("-b", args)
            return args[-1]
        sql = script()
        self.assertLess(sql.index("CREATE TABLE #DISABLETRGEMDSMASTER"),
                        sql.index("INSERT INTO"))
        self.assertNotIn("VALUES(24434", sql)
        self.assertIn("VALUES(0,'SYSTEM HOTEL')", sql)
        self.assertIn("'endpointUrl','https://nodejs4001'", sql)
        sql = script({"hotel": {"install": True, "hotelid": 31574,
                                "hotelname": "Otel"}})
        self.assertIn("VALUES(31574,'Otel')", sql)


    def test_file_uploader_can_be_pinned_to_the_node_that_holds_its_files(self):
        def pod(values):
            return named(render(values), "Deployment", "file-uploader")[
                "spec"]["template"]["spec"]
        self.assertNotIn("nodeSelector", pod({"fileUploader": {"install": True}}))
        self.assertEqual(pod({"fileUploader": {
            "install": True,
            "nodeSelector": {"kubernetes.io/hostname": "hotel-01"},
        }})["nodeSelector"], {"kubernetes.io/hostname": "hotel-01"})


if __name__ == "__main__":
    unittest.main()
