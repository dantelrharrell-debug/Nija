#!/bin/bash
set -uo pipefail
cd ~/repos/Nija
d=$(mktemp -d); chmod 700 $d; k=$d/nija-sqlite-ci.rsa
(umask 077; openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:4096 -out $k 2>/dev/null)
for svc in api dashboard gateway; do
  docker buildx build --platform linux/amd64 --load --progress=plain \
    --build-context nija-candidate-support=${NIJA_ALPINE_SUPPORT:?set to the candidate support dir} \
    --secret id=nija-sqlite-ci-key,src=$k \
    -f $HOME/repos/Nija/docs/security/alpine-r100/Dockerfile.$svc.alpine-r100 -t nija-alpine-$svc:r100 . > build-$svc-r100.log 2>&1
  echo "$svc exit=$? id=$(docker image inspect -f '{{.Id}}' nija-alpine-$svc:r100 2>/dev/null)"
done
rm -rf $d
