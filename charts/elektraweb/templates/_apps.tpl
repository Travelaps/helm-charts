{{/*
elektraweb.app: tek konteynerli HTTP uygulamasi icin Deployment + Service
(ve secretEnv verilmisse Secret) uretir. Parametreler (dict):
  root          chart kok context'i ($)
  key           values anahtari (hata mesajlari icin), or. posApi
  config        uygulamanin values'u (.Values.<key>)
  name          Deployment/Service/konteyner adi ve k8s-app etiketi
  port          konteynerin dinledigi ve Service'in actigi port
  env           chart'in hesapladigi varsayilan env; config.env ayni anahtari ezer
  volumes       (opsiyonel) pod volume listesi
  volumeMounts  (opsiyonel) konteyner volumeMount listesi
  checksum      (opsiyonel) degisince pod'un yeniden baslatilacagi ek icerik
Uygulamalar bellekte WebSocket/oturum tuttugu icin replica sayisi 1'dir.
*/}}
{{- define "elektraweb.app" -}}
{{- $root := .root -}}
{{- $config := .config -}}
{{- $name := .name -}}
{{- $secretEnv := $config.secretEnv | default dict -}}
{{- $env := merge (deepCopy ($config.env | default dict)) (deepCopy (.env | default dict)) -}}
{{- range $key, $_ := $secretEnv }}
{{- $_ := unset $env $key }}
{{- end }}
{{- if $secretEnv }}
apiVersion: v1
kind: Secret
metadata:
  name: {{ $name }}-env
  namespace: {{ $root.Release.Namespace }}
  labels:
    k8s-app: {{ $name }}
type: Opaque
stringData:
  {{- range $key, $value := $secretEnv }}
  {{ $key }}: {{ $value | toString | quote }}
  {{- end }}
---
{{- end }}
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ $name }}
  namespace: {{ $root.Release.Namespace }}
  labels:
    k8s-app: {{ $name }}
spec:
  replicas: 1
  selector:
    matchLabels:
      k8s-app: {{ $name }}
  template:
    metadata:
      labels:
        k8s-app: {{ $name }}
      annotations:
        checksum/config: {{ list $env $secretEnv (.checksum | default "") | toJson | sha256sum }}
    spec:
      imagePullSecrets:
        - name: regcred
      containers:
        - name: {{ $name }}
          image: {{ if $root.Values.proxy.enabled }}{{ $root.Values.proxy.url }}/{{ end }}{{ required (printf "%s.image is required" .key) $config.image }}
          ports:
            - name: http
              containerPort: {{ .port }}
              protocol: TCP
          {{- if $env }}
          env:
            {{- range $key, $value := $env }}
            - name: {{ $key }}
              value: {{ $value | toString | quote }}
            {{- end }}
          {{- end }}
          {{- if or $secretEnv $config.existingSecret }}
          envFrom:
            {{- if $secretEnv }}
            - secretRef:
                name: {{ $name }}-env
            {{- end }}
            {{- with $config.existingSecret }}
            - secretRef:
                name: {{ . }}
            {{- end }}
          {{- end }}
          readinessProbe:
            httpGet:
              path: /
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 5
            failureThreshold: 6
          {{- with $config.resources }}
          resources:
            {{- toYaml . | nindent 12 }}
          {{- end }}
          {{- with .volumeMounts }}
          volumeMounts:
            {{- toYaml . | nindent 12 }}
          {{- end }}
      {{- with .volumes }}
      volumes:
        {{- toYaml . | nindent 8 }}
      {{- end }}
---
apiVersion: v1
kind: Service
metadata:
  name: {{ $name }}
  namespace: {{ $root.Release.Namespace }}
  labels:
    k8s-app: {{ $name }}
spec:
  type: ClusterIP
  selector:
    k8s-app: {{ $name }}
  ports:
    - name: http
      protocol: TCP
      port: {{ .port }}
      targetPort: http
{{- end -}}
