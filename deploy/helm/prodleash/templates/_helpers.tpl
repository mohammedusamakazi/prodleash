{{- define "prodleash.labels" -}}
app.kubernetes.io/name: prodleash
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end }}

{{- define "prodleash.image" -}}
{{ .Values.image.repository }}{{ if .Values.image.digest }}@{{ .Values.image.digest }}{{ else }}:{{ .Values.image.tag | default .Chart.AppVersion }}{{ end }}
{{- end }}

{{- define "prodleash.targets" -}}
{{ dict "targets" .Values.targets | toYaml }}
{{- end }}

{{- define "prodleash.sandboxImage" -}}
{{- with .Values.terraform.sandbox.image -}}
{{ .repository }}{{ if .digest }}@{{ .digest }}{{ else }}:{{ .tag | default (printf "%s-sandbox" $.Chart.AppVersion) }}{{ end }}
{{- end -}}
{{- end }}

{{/* What the gateway and the executors share. */}}
{{- define "prodleash.env" -}}
- {name: PRODLEASH_KUBE_URL, value: "https://kubernetes.default.svc"}
- {name: PRODLEASH_KUBE_CA_FILE, value: /var/run/secrets/kubernetes.io/serviceaccount/ca.crt}
- {name: PRODLEASH_KUBE_TOKEN_FILE, value: /var/run/secrets/kubernetes.io/serviceaccount/token}
- name: PRODLEASH_DATABASE_URL
  valueFrom: {secretKeyRef: {name: {{ .Values.secretName }}, key: database-url}}
{{- with .Values.prometheus.url }}
- {name: PRODLEASH_PROMETHEUS_URL, value: {{ . | quote }}}
{{- end }}
{{- with .Values.prometheus.query }}
- {name: PRODLEASH_TRAFFIC_QUERY, value: {{ . | quote }}}
{{- end }}
{{- end }}

{{- define "prodleash.podSecurity" -}}
{runAsNonRoot: true, runAsUser: 10001, runAsGroup: 10001, seccompProfile: {type: RuntimeDefault}}
{{- end }}

{{- define "prodleash.containerSecurity" -}}
{allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
{{- end }}
