#!/usr/bin/env bash
set -u
group=$1
id=$2
max_attempts=${3:-24}
interval=${4:-30}
field=status
if [ "$group" = deployment ]; then
  field=deployment_status
fi
for ((attempt=1; attempt<=max_attempts; attempt++)); do
  status=$(distil "$group" status --output json "$id" 2>/dev/null | python3 -c "import sys, json; d=json.load(sys.stdin); print(d.get('$field', ''))" 2>/dev/null)
  case "$status" in
    JOB_SUCCESS) echo "$status"; exit 0 ;;
    JOB_FAILURE|JOB_STOPPED) echo "$status"; exit 1 ;;
  esac
  sleep "$interval"
done
echo "${status:-no status read}: still running after $max_attempts checks"
exit 2
