{{- define "personel.gatewayServices" -}}
{{- $gateway := .Values.istio.gateway -}}
{{- $attach := not $gateway.create -}}
{{- if $attach -}}
{{- if not $gateway.namespace -}}
{{- fail "istio.gateway.namespace is required when istio.gateway.create=false: elektraweb gateway'inin namespace'i (or. default)" -}}
{{- end -}}
{{- end -}}
{{- $sectionPrefix := ternary "https-personel-" "https-" $attach -}}
{{- $services := list -}}
{{- $services = append $services (dict "name" "worker" "config" .Values.worker "backend" "nodejs-http" "port" 8080 "secret" "nodejs3013-cert" "timeout" "600s" "sectionName" (printf "%sworker" $sectionPrefix)) -}}
{{- range $service := list
  (dict "name" "angus" "config" .Values.angus "backend" "angus" "port" 80 "secret" "personel-cert")
  (dict "name" "reporting" "config" .Values.reporting "backend" "reportingcore" "port" 5000 "secret" "personelreport-cert")
}}
{{- if $service.config.install -}}
{{- $services = append $services (dict "name" $service.name "config" $service.config "backend" $service.backend "port" $service.port "secret" $service.secret "sectionName" (printf "%s%s" $sectionPrefix $service.name)) -}}
{{- end -}}
{{- end -}}
{{- $wildcard := include "personel.gatewayWildcard" . | fromYaml -}}
{{- $hosts := dict -}}
{{- range $service := $services -}}
{{- $host := required (printf "%s.host is required for gateway routing" $service.name) $service.config.host -}}
{{- if hasKey $hosts $host -}}
{{- fail (printf "Gateway host %s is configured more than once" $host) -}}
{{- end -}}
{{- $_ := set $hosts $host true -}}
{{- /* Attach modunda elektraweb gateway'inin, create modunda kendi gateway'inin "https" listener'i. */ -}}
{{- $shared := eq (include "personel.wildcardMatch" (dict "suffix" $wildcard.suffix "host" $host)) "true" -}}
{{- $_ := set $service "wildcard" $shared -}}
{{- if $shared -}}
{{- $_ := set $service "sectionName" "https" -}}
{{- end -}}
{{- end -}}
{{- toYaml $services -}}
{{- end -}}

{{- /*
Ayni wildcard sertifikayi paylasan hostlar tek HTTPS listener'da toplanir.
Host basina ayri listener + ortak sertifika + ayni IP durumunda tarayici
HTTP/2 baglantisini hostlar arasinda yeniden kullanir (connection
coalescing); Envoy istegi SNI ile sectigi listener'da bulamaz ve 404 doner.
*/ -}}
{{- define "personel.gatewayWildcard" -}}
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
{{- define "personel.wildcardMatch" -}}
{{- if and .suffix (hasSuffix .suffix .host) -}}
{{- $label := trimSuffix .suffix .host -}}
{{- if and $label (not (contains "." $label)) -}}true{{- end -}}
{{- end -}}
{{- end -}}
