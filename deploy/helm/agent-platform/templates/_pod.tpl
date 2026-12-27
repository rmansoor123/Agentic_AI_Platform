{{/* The pod of one service or job. Call with (dict "root" $ "name" $name "s" $s). */}}
{{- define "pod" -}}
{{- $root := .root }}{{ $name := .name }}{{ $s := .s }}
metadata:
  labels:
    app: {{ $name }}
    {{- range $s.networks }}
    net/{{ . }}: "true"
    {{- end }}
  annotations:
    checksum/files: {{ range $s.volumes }}{{ if eq .kind "config" }}{{ $root.Files.Get (printf "files/%s.json" .name) | sha256sum | trunc 12 }}{{ end }}{{ end }}x
    {{- if has "none" $s.networks }}
    linkerd.io/inject: disabled
    {{- end }}
    {{- if eq $name "edge" }}
    config.linkerd.io/default-inbound-policy: all-unauthenticated   # people come from outside the mesh, over TLS
    {{- end }}
    {{- with $s.opaquePorts }}
    config.linkerd.io/opaque-ports: {{ . | quote }}
    {{- end }}
spec:
  automountServiceAccountToken: {{ not (has "none" $s.networks) }}
  serviceAccountName: {{ if has "none" $s.networks }}default{{ else }}{{ $name }}{{ end }}
  enableServiceLinks: false
  {{- if $s.runAsRoot }}
  securityContext: {sysctls: [{name: net.ipv4.ip_unprivileged_port_start, value: "0"}]}
  {{- else if not (has "none" $s.networks) }}
  securityContext: {fsGroupChangePolicy: OnRootMismatch}
  {{- end }}
  {{- if has "web" $s.networks }}
  hostAliases:
    - ip: {{ $root.Values.webClusterIP }}
      hostnames: {{ (index $root.Values.services "merchant-web").aliases | toJson }}
  {{- end }}
  {{- $disks := list }}{{ range $s.volumes }}{{ if and (eq .kind "disk") (not .readOnly) }}{{ $disks = append $disks . }}{{ end }}{{ end }}
  {{- if $disks }}
  initContainers:
    # A new disk belongs to root; compose copies the owner from the image, Kubernetes does not.
    - name: disk-owner
      image: {{ include "image" (dict "root" $root "image" "agent-platform:dev") }}
      command: [sh, -c, {{ range $i, $d := $disks }}{{ if $i }} {{ end }}{{ printf "chmod 0777 %s" $d.path | quote }}{{ end }}]
      securityContext: {runAsUser: 0, allowPrivilegeEscalation: false}
      volumeMounts:
        {{- range $disks }}
        - {name: {{ .name }}, mountPath: {{ .path }}}
        {{- end }}
  {{- end }}
  containers:
    - name: {{ $name }}
      image: {{ include "image" (dict "root" $root "image" $s.image) }}
      imagePullPolicy: IfNotPresent
      {{- with $s.command }}
      command: {{ toJson . }}
      {{- end }}
      {{- with $s.args }}
      args: {{ toJson . }}
      {{- end }}
      env:
        {{- range $s.secrets }}
        - {name: {{ . }}, valueFrom: {secretKeyRef: {name: {{ $name }}, key: {{ . }}}}}
        {{- end }}
        {{- range $k, $v := $s.env }}
        - {name: {{ $k }}, value: {{ $v | quote }}}
        {{- end }}
      resources:
        requests: {cpu: 10m, memory: 64Mi}
        limits: {memory: {{ $s.memory }}}
      securityContext:
        allowPrivilegeEscalation: false
        {{- if $s.runAsRoot }}
        runAsUser: 0
        {{- end }}
        {{- if $s.readOnlyRoot }}
        readOnlyRootFilesystem: true
        {{- end }}
        {{- if $s.dropCapabilities }}
        capabilities: {drop: [ALL]{{ with $s.addCapabilities }}, add: {{ toJson . }}{{ end }}}
        {{- end }}
      {{- with $s.probe }}
      {{- $check := "" }}
      {{- if .http }}{{ $check = printf "httpGet: %s" (toJson .http) }}{{ else }}{{ $check = printf "exec: {command: %s}" (toJson .exec) }}{{ end }}
      startupProbe: {periodSeconds: 3, timeoutSeconds: 10, failureThreshold: 100, {{ $check }}}
      readinessProbe: {periodSeconds: 10, timeoutSeconds: 10, {{ $check }}}
      livenessProbe: {periodSeconds: 30, timeoutSeconds: 15, failureThreshold: 4, {{ $check }}}
      {{- end }}
      volumeMounts:
        {{- range $s.volumes }}
        {{- if eq .kind "config" }}
        - {name: {{ .name }}, mountPath: {{ .path }}, readOnly: true{{ with .file }}, subPath: {{ . }}{{ end }}}
        {{- else if eq .kind "secret" }}
        - {name: secrets, mountPath: {{ .path }}, readOnly: true, subPath: {{ .name }}}
        {{- else }}
        - {name: {{ .name }}, mountPath: {{ .path }}{{ if .readOnly }}, readOnly: true{{ end }}}
        {{- end }}
        {{- end }}
  volumes:
    {{- $secret := false }}
    {{- range $s.volumes }}
    {{- if eq .kind "config" }}
    {{- $files := $root.Files.Get (printf "files/%s.json" .name) | fromJson }}
    - name: {{ .name }}
      configMap:
        name: {{ .name }}
        items:
          {{- range $path, $_ := $files }}
          - {key: {{ $path | replace "/" "__" }}, path: {{ $path }}}
          {{- end }}
    {{- else if eq .kind "disk" }}
    - {name: {{ .name }}, persistentVolumeClaim: {claimName: {{ .name }}}}
    {{- else if eq .kind "memory" }}
    - {name: {{ .name }}, emptyDir: {medium: Memory, sizeLimit: {{ .size }}}}
    {{- else }}{{ $secret = true }}
    {{- end }}
    {{- end }}
    {{- if $secret }}
    - {name: secrets, secret: {secretName: {{ $name }}}}
    {{- end }}
{{- end }}

{{- define "image" -}}
{{- get .root.Values.images .image | default .image -}}
{{- end }}
