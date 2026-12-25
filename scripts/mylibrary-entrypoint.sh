#!/usr/bin/env bash
# Only hermes-daoyuan uses this wrapper. A macOS bind mount may not have the
# container user's uid. Keep the export read-only and adapt ownership in RAM.
set -eu
umask 077

prepare_library_client() (
    set -eu
    dest=/opt/mylibrary
    source=/run/mylibrary-export
    [[ "${HERMES_PROFILE:-}" == daoyuan ]]
    [[ "$(stat -f -c %T "$dest")" == tmpfs ]]
    install -d -m 0755 "$dest" "$dest/skills"
    for file in daoyuan_library.py hermes_video_preflight.py; do
        install -m 0444 "$source/$file" "$dest/$file"
    done
    for name in mylibrary-read mylibrary-archive; do
        if [[ -f "/run/mylibrary-skills/$name.md" ]]; then
            install -D -m 0444 "/run/mylibrary-skills/$name.md" "$dest/skills/$name/SKILL.md"
        fi
    done
    install -m 0400 -o hermes "$source/client.json" "$dest/client.json"
)

# A missing optional client must not take the Feishu gateway down.
set +e
prepare_library_client
result=$?
set -e
if [[ "$result" != 0 ]]; then
    echo 'MyLibrary client unavailable. Check the Daoyuan export.' >&2
fi
exec /opt/hermes/entrypoint-wrapper.sh "$@"
