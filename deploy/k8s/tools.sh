#!/bin/sh
# The command line tools for Kubernetes, pinned and checked, into .tools/ of this project. Nothing is installed on the machine.
set -eu
cd "$(dirname "$0")/../.."
[ "$(uname -sm)" = "Darwin arm64" ] || { echo "written for a Mac with Apple silicon; install kind, helm, linkerd, cosign and syft yourself into .tools/"; exit 1; }
mkdir -p .tools
get() { # name url sha256 [file inside the archive]
  if [ -x ".tools/$1" ]; then return; fi
  tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
  curl -fsSL -o "$tmp/file" "$2"
  echo "$3  $tmp/file" | shasum -a 256 -c - >/dev/null || { echo "$1: the download is not what it should be"; exit 1; }
  if [ $# -gt 3 ]; then tar -xzf "$tmp/file" -C "$tmp" "$4"; mv "$tmp/$4" "$tmp/file"; fi
  install -m 755 "$tmp/file" ".tools/$1"; echo "installed .tools/$1"
}
H=https://github.com
get kind $H/kubernetes-sigs/kind/releases/download/v0.33.0/kind-darwin-arm64 0c8c7dbe5e23594a198b786c4bc13dacc101fa6196b0cb0b23a1ca44e61f4b4f
get helm https://get.helm.sh/helm-v4.3.3-darwin-arm64.tar.gz f9159afca8952e25e7fd4f9b74b07cb402b11a6c38c5366f930cfd2ef27f5462 darwin-arm64/helm
get linkerd $H/linkerd/linkerd2/releases/download/edge-26.12.5/linkerd2-cli-edge-26.12.5-darwin-arm64 8d0bba74ecf795e558ac34a399360c9010cd39fe237e9569854cfd9378412f38
get cosign $H/sigstore/cosign/releases/download/v3.1.7/cosign-darwin-arm64 b631fe3891235e5359c0564b789b958862b36cb16ef476954caac7e57c150522
get syft $H/anchore/syft/releases/download/v1.58.0/syft_1.58.0_darwin_arm64.tar.gz 24818be31c9473ad791e80802412e0942da8a2747facb53432b0c3053a699053 syft
