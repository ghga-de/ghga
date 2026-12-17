{{- /*
One Strimzi KafkaTopic per `_topics` entry that carries a `kafkaTopic` block.
Topics without one are left to broker auto-creation and its defaults.
Strimzi deletes the topic and its records when the CR goes, so Helm keeps it on uninstall.
*/ -}}
{{- define "ghga-common.kafkatopic" -}}
{{- if .Values.kafkaTopic.enabled -}}
{{- range $topicKey, $topicValue := .Values._topics }}
{{- with $topicValue.kafkaTopic }}
{{- $topicName := $.Values.topicPrefix | empty | ternary $topicValue.topic.value (printf "%s-%s" $.Values.topicPrefix $topicValue.topic.value) }}
---
apiVersion: {{ $.Values.strimziApiVersion }}
kind: KafkaTopic
metadata:
  labels:
    strimzi.io/cluster: {{ $.Values.kafkaTopic.clusterName }}
    {{- if $.Values.commonLabels }}
    {{- include "common.tplvalues.render" ( dict "value" $.Values.commonLabels "context" $ ) | nindent 4 }}
    {{- end }}
  annotations:
    helm.sh/resource-policy: keep
    {{- if $.Values.commonAnnotations }}
    {{- include "common.tplvalues.render" ( dict "value" $.Values.commonAnnotations "context" $ ) | nindent 4 }}
    {{- end }}
  name: {{ $topicName | lower | replace "_" "-" | replace "." "-" | trunc 63 | trimSuffix "-" }}
  namespace: {{ $.Values.kafkaTopic.clusterNamespace }}
spec:
  topicName: {{ $topicName }}
  {{- with .partitions }}
  partitions: {{ . }}
  {{- end }}
  {{- with .replicas }}
  replicas: {{ . }}
  {{- end }}
  {{- with .config }}
  config:
    {{- toYaml . | nindent 4 }}
  {{- end }}
{{- end }}
{{- end }}
{{- end -}}
{{- end -}}
