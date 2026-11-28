#!/usr/bin/env bash
set -u
group=$1
id=$2
field=status
if [ "$group" = deployment ]; then
  field=deployment_status
fi
for attempt in 1 2 3 4 5 6 7 8; do
  status=$(distil "$group" status --output json "$id" 2>/dev/null | python3 -c "import sys, json; d=json.load(sys.stdin); print(d.get('$field', ''))" 2>/dev/null)
  case "$status" in
    JOB_SUCCESS) echo "$status"; exit 0 ;;
    JOB_FAILURE|JOB_STOPPED) echo "$status"; exit 1 ;;
  esac
  sleep 30
done
echo "${status:-no status read}: still running"
exit 2
