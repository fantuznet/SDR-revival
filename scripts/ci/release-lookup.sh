#!/usr/bin/env bash
# Source from release jobs. GitHub's REST lookup by tag only covers published
# releases. List as the authenticated writer to include pending drafts, then
# pin the numeric release ID for subsequent reads in this job.

release_path_for_tag() (
  set -o pipefail
  local id
  if [[ $# != 1 || ( $1 != --required && $1 != --allow-missing ) ]]; then
    echo "Expected --required or --allow-missing for release lookup" >&2
    return 2
  fi
  # Keep only tag/ID pairs from each page. Stop at 100 pages of 100 releases,
  # rejecting overflow so a partial lookup can never authorize creation.
  id=$(gh api --paginate "repos/${GH_REPO:?}/releases?per_page=100" \
      --jq 'if type == "array" then map({tag_name,id}) else error("invalid release list") end' |
    jq -ner --arg tag "${RELEASE_TAG:?}" '
      [limit(101; inputs)] |
      if length > 100 then error("release lookup exceeded 100 pages") else . end |
      if length == 0 or any(.[]; type != "array" or length > 100) or any(.[][]; (.tag_name | type) != "string")
      then error("invalid release list") else . end |
      [.[][] | select(.tag_name == $tag) | .id] |
      if length == 0 then "absent"
      elif length == 1 and (.[0] | type) == "number" then .[0]
      else error("ambiguous or invalid release ID for " + $tag) end
    ') || return 1
  if [[ $id == absent && $1 == --allow-missing ]]; then
    return 0
  fi
  [[ $id =~ ^[1-9][0-9]*$ ]] || { echo "Missing or invalid release ID for $RELEASE_TAG" >&2; return 1; }
  echo "repos/$GH_REPO/releases/$id"
)

read_release() (
  set -o pipefail
  gh api "${1:?}" |
    jq -e --arg tag "${RELEASE_TAG:?}" --arg id "${1##*/}" '
      if .tag_name == $tag and (.id | tostring) == $id and (.draft | type) == "boolean"
      then . else error("release ID, tag or draft status changed unexpectedly") end
    '
)

assert_draft_release() (
  set -o pipefail
  read_release "$1" | jq -e 'if .draft then true else error("Refusing to change a published release") end' >/dev/null
)

# GitHub may acknowledge creation before the authenticated list shows the draft.
# Only a successful, complete list without this tag is safe to retry.
wait_for_created_draft() (
  local delay path
  for delay in 0 1 2 4 8; do
    if ((delay)); then
      echo "Waiting ${delay}s for GitHub to list the new $RELEASE_TAG draft" >&2
      sleep "$delay" || return 1
    fi
    path=$(release_path_for_tag --allow-missing) || return 1
    if [[ -n $path ]]; then
      assert_draft_release "$path" || return 1
      echo "$path"
      return 0
    fi
  done
  echo "GitHub still has not listed the $RELEASE_TAG draft. Re-run the failed jobs." >&2
  return 1
)
