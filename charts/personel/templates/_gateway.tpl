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
{{- $hosts := dict -}}
{{- range $service := $services -}}
{{- $host := required (printf "%s.host is required for gateway routing" $service.name) $service.config.host -}}
{{- if hasKey $hosts $host -}}
{{- fail (printf "Gateway host %s is configured more than once" $host) -}}
{{- end -}}
{{- $_ := set $hosts $host true -}}
{{- end -}}
{{- toYaml $services -}}
{{- end -}}
