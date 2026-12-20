{{- define "personel.gatewayServices" -}}
{{- $services := list -}}
{{- $services = append $services (dict "name" "worker" "config" .Values.worker "backend" "nodejs-http" "port" 8080 "secret" "nodejs3013-cert" "timeout" "600s") -}}
{{- range $service := list
  (dict "name" "angus" "config" .Values.angus "backend" "angus" "port" 80 "secret" "elektraweb-cert")
  (dict "name" "reporting" "config" .Values.reporting "backend" "reportingcore" "port" 5000 "secret" "elektrawebreport-cert")
}}
{{- if $service.config.install -}}
{{- $services = append $services $service -}}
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
