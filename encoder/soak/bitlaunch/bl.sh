#!/bin/sh
# BitLaunch API call: bl.sh METHOD PATH [< body.json]. Prints the response body, then a last
# line "HTTP <code>". The bearer token never appears on a command line, in the output or in a
# file of this harness: it is read at call time by the command in BITLAUNCH_TOKEN_CMD (its
# stdout is the token; e.g. a secret manager, or `sudo -n -u OTHER_USER cat FILE`), else from
# the variable BITLAUNCH_API_KEY in the environment.
m=$1; p=$2
if [ -n "${BITLAUNCH_TOKEN_CMD:-}" ]; then
  K=$(sh -c "$BITLAUNCH_TOKEN_CMD" | tr -d '"\r\n')
else
  K=${BITLAUNCH_API_KEY:-}
fi
[ -n "$K" ] || { echo "no BitLaunch token (BITLAUNCH_TOKEN_CMD or BITLAUNCH_API_KEY)" >&2; echo "HTTP 000"; exit 1; }
H=$(mktemp)
trap 'rm -f "$H"' EXIT
printf 'Authorization: Bearer %s\n' "$K" > "$H"
if [ "$m" = GET ] || [ "$m" = DELETE ]; then
  curl -sS -m 120 -X "$m" -H @"$H" -w "\nHTTP %{http_code}\n" "https://app.bitlaunch.io/api/$p" < /dev/null
else
  curl -sS -m 120 -X "$m" -H @"$H" -H "Content-Type: application/json" --data-binary @- \
    -w "\nHTTP %{http_code}\n" "https://app.bitlaunch.io/api/$p"
fi
