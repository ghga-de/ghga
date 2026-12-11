{{- define "ghga-common.initContainers" -}}
{{- $initContainers := .Values.initContainers -}}
{{- if .Values.migrationInitContainer.enabled -}}
{{- $defaultImage := include "common.images.image" (dict "imageRoot" $.Values.image "global" $.Values.global "chart" $.Chart) -}}
{{- $defaultPullPolicy := eq $.Values.image.tag "latest" | ternary "Always" "IfNotPresent" -}}
{{- $migrationContainer := dict
  "name" "migration"
  "image" (or .Values.migrationInitContainer.image $defaultImage)
  "imagePullPolicy" (or .Values.migrationInitContainer.imagePullPolicy $defaultPullPolicy)
  "executable" .Values.migrationInitContainer.executable
  "executableArgs" .Values.migrationInitContainer.executableArgs
  "env" .Values.migrationInitContainer.env
  "resources" .Values.migrationInitContainer.resources
  "volumeMounts" .Values.migrationInitContainer.volumeMounts
-}}
{{- $initContainers = prepend $initContainers $migrationContainer -}}
{{- end -}}
{{- include "ghga-common.initContainerList" (list $ $initContainers) -}}
{{- end -}}

{{- /* Renders the given init containers. Jobs and CronJobs pass only
     .Values.initContainers: the Deployment already runs the migration. */}}
{{- define "ghga-common.initContainerList" -}}
{{- $ := index . 0 -}}
{{- $initContainers := index . 1 -}}
{{- if $initContainers -}}
{{- range $index, $container := $initContainers }}
- name: {{ $container.name | default (printf "init-%d" $index) }}
  image: {{ $container.image | default (include "common.images.image" (dict "imageRoot" $.Values.image "global" $.Values.global "chart" $.Chart)) }}
  imagePullPolicy: {{ $container.imagePullPolicy | default (eq $.Values.image.tag "latest" | ternary "Always" "IfNotPresent") $.Values.image.pullPolicy }}
  {{- include "ghga-common.command-args" (list $ $container.executable $container.executableArgs)  | nindent 2 }}
  {{- if $container.env }}
  env: {{- toYaml $container.env | nindent 4 }}
  {{- end }}
  {{- $envVars := include "ghga-common.env-vars" $ | fromYaml | dig "envVars" list -}}
  {{- if and (not $container.env) $envVars }}
  env: {{- include "common.tplvalues.render" (dict "value" $envVars "context" $) | nindent 4 }}
  {{- end }}
  {{- /* the same envFrom as the main container: migrate-db reads the full service config */}}
  {{- if or $.Values.envVarsConfigMap $.Values.envVarsSecret }}
  envFrom:
    {{- if $.Values.envVarsConfigMap }}
    - configMapRef:
        name: {{ include "common.tplvalues.render" (dict "value" $.Values.envVarsConfigMap "context" $) }}
    {{- end }}
    {{- if $.Values.envVarsSecret }}
    - secretRef:
        name: {{ include "common.tplvalues.render" (dict "value" $.Values.envVarsSecret "context" $) }}
    {{- end }}
  {{- end }}
  {{- if $.Values.containerSecurityContext.enabled }}
  securityContext: {{- omit $.Values.containerSecurityContext "enabled" | toYaml | nindent 4 }}
  {{- end }}
  {{- /* restartPolicy Always makes a native sidecar, which, unlike one in
       `sidecars`, does not keep a Job from completing. */}}
  {{- with $container.restartPolicy }}
  restartPolicy: {{ . }}
  {{- end }}
  {{- if $container.resources }}
  resources: {{- toYaml $container.resources | nindent 4 }}
  {{- end }}
  volumeMounts: {{- include "ghga-common.volumemounts" $ | nindent 4 }}
    {{- if $container.volumeMounts }}
    {{- include "common.tplvalues.render" (dict "value" $container.volumeMounts "context" $) | nindent 4 }}
    {{- end }}
{{- end -}}
{{- end -}}
{{- end -}}
