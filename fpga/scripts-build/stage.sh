#!/bin/bash
set -e
cd "$(dirname "$0")"
tag="$1-$2"
date -Is >logs/$tag.start
trap 'echo $? >logs/$tag.rc; date -Is >logs/$tag.end' EXIT
bash run.sh "$1" "$2" >logs/$tag.log 2>&1
