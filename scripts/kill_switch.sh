#!/usr/bin/env bash
# The BPADemo kill switch (stage 08). When on: the agent answers nothing, no notices are drafted, and no
# approval goes through (a waiting approval halts instead). Takes effect within 15 seconds.
# Usage: ./scripts/kill_switch.sh on "reason" | off | status
STAGE=08; source "$(dirname "$0")/../lib/common.sh"
require_context
case "${1:-status}" in
  on|off)
    v=$([ "$1" = on ] && echo true || echo false)
    aws dynamodb put-item --table-name "$TABLE_SETTINGS" --item "{\"setting\":{\"S\":\"${KILL_SWITCH_KEY}\"},\"on\":{\"BOOL\":${v}},\"reason\":{\"S\":\"${2:-}\"},\"by\":{\"S\":\"$(aws sts get-caller-identity --query Arn --output text)\"},\"at\":{\"S\":\"$(date -u +%FT%TZ)\"}}"
    ok "kill switch ${1}${2:+ (${2})}";;
  status)
    aws dynamodb get-item --table-name "$TABLE_SETTINGS" --key "{\"setting\":{\"S\":\"${KILL_SWITCH_KEY}\"}}" --consistent-read \
      --query 'Item.{on:on.BOOL,reason:reason.S,by:by.S,at:at.S}' --output table;;
  *) die "usage: $0 on \"reason\" | off | status";;
esac
