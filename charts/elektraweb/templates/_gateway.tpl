{{- define "elektraweb.gatewayServices" -}}
{{- $services := list -}}
{{- $services = append $services (dict "name" "worker" "config" .Values.worker "backend" "nodejs-http" "port" 8080 "secret" "nodejs4001-cert" "timeout" "600s") -}}
{{- range $service := list
  (dict "name" "angus" "config" .Values.angus "backend" "angus" "port" 80 "secret" "elektraweb-cert")
  (dict "name" "pos" "config" .Values.pos "backend" "pos-ng11" "port" 80 "secret" "elektrawebpos-cert")
  (dict "name" "reporting" "config" .Values.reporting "backend" "reportingcore" "port" 5000 "secret" "elektrawebreport-cert")
  (dict "name" "online-booking" "config" .Values.onlineBooking "backend" "online-booking" "port" 8080 "secret" "onlinebooking-cert")
  (dict "name" "callcenter" "config" .Values.callcenterintegration "backend" "call-center-integration" "port" 8000 "secret" "callcenterintegration-cert" "timeout" "3600s")
  (dict "name" "pos-api" "config" (.Values.posApi | default dict) "backend" "pos-nodejs" "port" 8000 "secret" "posapi-cert")
  (dict "name" "pos-ws" "config" (.Values.posWebSocket | default dict) "backend" "pos-web-socket" "port" 8000 "secret" "poswssvc-cert")
  (dict "name" "nams" "config" (.Values.nams | default dict) "backend" "night-audit-mail-service" "port" 1337 "secret" "nams-cert" "timeout" "3600s")
  (dict "name" "einvoice" "config" (.Values.eInvoice | default dict) "backend" "einvoice-integrator" "port" 8000 "secret" "einvoice-cert")
  (dict "name" "smart-menu" "config" (.Values.smartMenu | default dict) "backend" "pos-booking" "port" 8080 "secret" "menu-cert")
}}
{{- if $service.config.install -}}
{{- $services = append $services $service -}}
{{- end -}}
{{- end -}}
{{- if .Values.dashboardAccess.gateway.enabled -}}
{{- $services = append $services (dict "name" "dashboard" "config" .Values.dashboardAccess.gateway "backend" "kubernetes-dashboard" "namespace" .Values.dashboard.namespace "port" 443 "secret" "kubernetes-dashboard-cert") -}}
{{- end -}}
{{- $wildcard := include "elektraweb.gatewayWildcard" . | fromYaml -}}
{{- $hosts := dict -}}
{{- range $service := $services -}}
{{- $host := required (printf "%s.host is required for gateway routing" $service.name) $service.config.host -}}
{{- if hasKey $hosts $host -}}
{{- fail (printf "Gateway host %s is configured more than once" $host) -}}
{{- end -}}
{{- $_ := set $hosts $host true -}}
{{- $shared := eq (include "elektraweb.wildcardMatch" (dict "suffix" $wildcard.suffix "host" $host)) "true" -}}
{{- $_ := set $service "wildcard" $shared -}}
{{- $_ := set $service "sectionName" (ternary "https" (printf "https-%s" $service.name) $shared) -}}
{{- end -}}
{{- toYaml $services -}}
{{- end -}}

{{- define "elektraweb.personelListeners" -}}
{{- $listeners := list -}}
{{- $personel := .Values.istio.gateway.personel | default dict -}}
{{- if $personel.enabled -}}
{{- $wildcard := include "elektraweb.gatewayWildcard" . | fromYaml -}}
{{- $hosts := dict -}}
{{- range $service := include "elektraweb.gatewayServices" . | fromYamlArray -}}
{{- $_ := set $hosts $service.config.host true -}}
{{- end -}}
{{- $names := dict -}}
{{- range $listener := $personel.listeners | default list -}}
{{- $host := required "istio.gateway.personel.listeners.host is required" $listener.host -}}
{{- $service := required "istio.gateway.personel.listeners.service is required" $listener.service -}}
{{- if hasKey $hosts $host -}}
{{- fail (printf "Gateway host %s is configured more than once" $host) -}}
{{- end -}}
{{- if hasKey $names $service -}}
{{- fail (printf "Gateway listener https-personel-%s is configured more than once" $service) -}}
{{- end -}}
{{- $_ := set $hosts $host true -}}
{{- $_ := set $names $service true -}}
{{- $shared := eq (include "elektraweb.wildcardMatch" (dict "suffix" $wildcard.suffix "host" $host)) "true" -}}
{{- /* Wildcard listener'a giren host kendi sertifikasini kullanmaz. */ -}}
{{- $secret := $listener.tlsSecretName | default "" -}}
{{- if not $shared -}}
{{- $secret = required "istio.gateway.personel.listeners.tlsSecretName is required" $listener.tlsSecretName -}}
{{- end -}}
{{- $listeners = append $listeners (dict "service" $service "host" $host "tlsSecretName" $secret "wildcard" $shared) -}}
{{- end -}}
{{- if not $listeners -}}
{{- fail "istio.gateway.personel.listeners must have at least one entry when personel is enabled" -}}
{{- end -}}
{{- end -}}
{{- toYaml $listeners -}}
{{- end -}}

{{- /*
Ayni wildcard sertifikayi paylasan hostlar tek HTTPS listener'da toplanir.
Host basina ayri listener + ortak sertifika + ayni IP durumunda tarayici
HTTP/2 baglantisini hostlar arasinda yeniden kullanir (connection
coalescing); Envoy istegi SNI ile sectigi listener'da bulamaz ve 404 doner.
*/ -}}
{{- define "elektraweb.gatewayWildcard" -}}
{{- $wildcard := .Values.istio.gateway.wildcard | default dict -}}
{{- if $wildcard.enabled -}}
{{- $host := required "istio.gateway.wildcard.host is required when istio.gateway.wildcard.enabled=true (or. *.otel.example.com)" $wildcard.host -}}
{{- $domain := trimPrefix "*." $host -}}
{{- if or (not (hasPrefix "*." $host)) (not $domain) (contains "*" $domain) -}}
{{- fail (printf "istio.gateway.wildcard.host must look like *.otel.example.com, got %s" $host) -}}
{{- end -}}
{{- toYaml (dict "host" $host "suffix" (printf ".%s" $domain) "tlsSecretName" ($wildcard.tlsSecretName | default "")) -}}
{{- end -}}
{{- end -}}

{{- /* "true" when .host is exactly one label under the wildcard domain (.suffix). */ -}}
{{- define "elektraweb.wildcardMatch" -}}
{{- if and .suffix (hasSuffix .suffix .host) -}}
{{- $label := trimSuffix .suffix .host -}}
{{- if and $label (not (contains "." $label)) -}}true{{- end -}}
{{- end -}}
{{- end -}}
