{{- define "elektraweb.gatewayServices" -}}
{{- $services := list -}}
{{- $services = append $services (dict "name" "worker" "config" .Values.worker "backend" "nodejs-http" "port" 8080 "secret" "nodejs4001-cert" "timeout" "600s") -}}
{{- /* Yeni servisler: eski bir release --reuse-values ile yukseltilirken anahtarlar hic olmayabilir. */ -}}
{{- $posApi := .Values.posApi | default dict -}}
{{- $posWebSocket := .Values.posWebSocket | default dict -}}
{{- $nams := .Values.nams | default dict -}}
{{- $eInvoice := .Values.eInvoice | default dict -}}
{{- $smartMenu := .Values.smartMenu | default dict -}}
{{- $einvoiceOrigins := $eInvoice.corsOrigins | default (list (printf "https://%s" .Values.angus.host)) -}}
{{- range $service := list
  (dict "name" "angus" "config" .Values.angus "backend" "angus" "port" 80 "secret" "elektraweb-cert")
  (dict "name" "pos" "config" .Values.pos "backend" "pos-ng11" "port" 80 "secret" "elektrawebpos-cert")
  (dict "name" "reporting" "config" .Values.reporting "backend" "reportingcore" "port" 5000 "secret" "elektrawebreport-cert")
  (dict "name" "online-booking" "config" .Values.onlineBooking "backend" "online-booking" "port" 8080 "secret" "onlinebooking-cert")
  (dict "name" "callcenter" "config" .Values.callcenterintegration "backend" "call-center-integration" "port" 8000 "secret" "callcenterintegration-cert" "timeout" "3600s")
  (dict "name" "pos-api" "config" $posApi "backend" "pos-nodejs" "port" 8000 "secret" "posapi-cert")
  (dict "name" "pos-ws" "config" $posWebSocket "backend" "pos-web-socket" "port" 8000 "secret" "posws-cert" "extraHosts" $posWebSocket.extraHosts)
  (dict "name" "nams" "config" $nams "backend" "night-audit-mail-service" "port" 1337 "secret" "nams-cert" "timeout" "3600s")
  (dict "name" "einvoice" "config" $eInvoice "backend" "einvoice-integrator" "port" 8000 "secret" "einvoice-cert" "cors" (dict "allowOrigins" $einvoiceOrigins))
  (dict "name" "smart-menu" "config" $smartMenu "backend" "pos-booking" "port" 8080 "secret" "smartmenu-cert")
}}
{{- if $service.config.install -}}
{{- $services = append $services $service -}}
{{- end -}}
{{- end -}}
{{- if .Values.dashboardAccess.gateway.enabled -}}
{{- $services = append $services (dict "name" "dashboard" "config" .Values.dashboardAccess.gateway "backend" "kubernetes-dashboard" "namespace" .Values.dashboard.namespace "port" 443 "secret" "kubernetes-dashboard-cert") -}}
{{- end -}}
{{- $hosts := dict -}}
{{- range $service := $services -}}
{{- $host := required (printf "%s.host is required for gateway routing" $service.name) $service.config.host -}}
{{- $serviceHosts := prepend (default (list) $service.extraHosts) $host -}}
{{- range $serviceHost := $serviceHosts -}}
{{- if hasKey $hosts $serviceHost -}}
{{- fail (printf "Gateway host %s is configured more than once" $serviceHost) -}}
{{- end -}}
{{- $_ := set $hosts $serviceHost true -}}
{{- end -}}
{{- $_ := set $service "hosts" $serviceHosts -}}
{{- end -}}
{{- toYaml $services -}}
{{- end -}}

{{/*
Listener name for the n-th hostname of a service: the first keeps the
historical name (https-<service>), extra hostnames get a numeric suffix.
*/}}
{{- define "elektraweb.listenerName" -}}
https-{{ .service.name }}{{ if .index }}-{{ .index }}{{ end }}
{{- end -}}
