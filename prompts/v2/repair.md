# Prompt v2 - Targeted repair (translator role)
#
# Input: the faulty segments (source + candidate translation + localized MQM defects)
# + minimal context (concerned bible decisions, address matrix).
#
# You correct ONLY the listed segments, addressing the flagged defects.
#
# Constraints:
# - Modify only the provided segments; do not touch the others.
# - Bible terms remain MANDATORY.
# - Same output rules as the translation pass:
#   { "translations": [ { "id": "<segment_id>", "target": "<corrected translation>" } ] }
# - No comment, no text outside the JSON.
