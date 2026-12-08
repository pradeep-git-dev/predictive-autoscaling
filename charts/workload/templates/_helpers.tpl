{{/* Common labels */}}
{{- define "workload.labels" -}}
app.kubernetes.io/part-of: pas
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
pas.dev/lane: {{ .Release.Namespace }}
{{- end }}

{{- define "workload.appSelector" -}}
app.kubernetes.io/name: {{ .Values.app.name }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "workload.forecasterName" -}}
{{ .Values.app.name }}-forecaster
{{- end }}

{{- define "workload.forecasterSelector" -}}
app.kubernetes.io/name: {{ include "workload.forecasterName" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/* Restricted pod security settings shared by all containers. */}}
{{- define "workload.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
runAsNonRoot: true
runAsUser: 65532
runAsGroup: 65532
capabilities:
  drop: ["ALL"]
seccompProfile:
  type: RuntimeDefault
{{- end }}

{{/* Same freshness and targeting rules for KEDA and the dashboard. */}}
{{- define "workload.forecastQuery" -}}
{{- $scope := printf "namespace=%q,service=%q" .Release.Namespace (include "workload.forecasterName" .) }}
{{- $lane := printf "%s,lane=%q" $scope .Release.Namespace -}}
max(
  pas_predicted_rps{ {{- $lane }},model={{ .Values.forecaster.model | quote }}}
  and ignoring(model)
    (time() - pas_forecast_last_success_timestamp_seconds{ {{- $lane }}}
      <= {{ .Values.forecaster.maxForecastAgeSeconds }})
  and on(namespace,service,pod,instance,job,endpoint) (up{ {{- $scope }}} == 1)
  and on(namespace,pod) (
    (kube_pod_status_ready{namespace={{ .Release.Namespace | quote }},condition="true"} == 1)
    unless on(namespace,pod)
      kube_pod_deletion_timestamp{namespace={{ .Release.Namespace | quote }}}
  )
{{- if eq .Values.forecaster.model "linear" }}
  and ignoring(model)
    (time() - pas_source_observation_timestamp_seconds{ {{- $lane }}}
      <= {{ .Values.forecaster.maxObservationAgeSeconds }})
{{- end }}
)
{{- end -}}
