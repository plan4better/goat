#!/bin/sh
# NSJAIL_PATH of the GOAT workers: adjusts the jail config Windmill renders for
# a job, then runs nsjail with the arguments it was given.
#
# Windmill calls `$NSJAIL_PATH --config <file> -- <command>` from the job
# directory, with a config built from a template compiled into its binary.
# The template caps every job at 4 GiB of address space, 1000 s of CPU time
# and 1000 MB per file, and binds only the runtime read-only. This script
#
#   - replaces those three limits with NSJAIL_RLIMIT_AS (MiB),
#     NSJAIL_RLIMIT_CPU (seconds) and NSJAIL_RLIMIT_FSIZE (MiB), each a number
#     or "inf" (the default). Address space is virtual memory, which DuckDB
#     reserves far beyond what it uses; the container's memory limit bounds
#     real memory and the jail's time_limit (the job timeout) bounds time;
#   - binds each directory of NSJAIL_RW_BINDS (":"-separated, absolute)
#     read-write at the same path, for deployments that keep layer data on
#     the local filesystem;
#   - binds the DuckDB extensions baked into the image read-only where DuckDB
#     looks for them in the jail ($HOME is /tmp there), so no job downloads
#     them.
#
# Windmill starts nsjail with an emptied environment, so the settings are read
# from the environment of the process that started this script: the worker.
# Nothing here is exported, and nsjail passes its own environment on to the
# job, so the job sees none of these values; PWD, which the shell sets, is
# removed again.
set -eu
unset PWD

if [ "${1:-}" != "--config" ] || [ ! -f "${2:-}" ]; then
  exec /bin/nsjail "$@"
fi
config=$2

setting() {
  tr '\0' '\n' < "/proc/$PPID/environ" | sed -n "s/^$1=//p" | tail -n 1
}

for limit in as cpu fsize; do
  name=NSJAIL_RLIMIT_$(echo "$limit" | tr 'a-z' 'A-Z')
  value=$(setting "$name")
  value=${value:-inf}
  sed -i "/^[[:space:]]*rlimit_${limit}\(_type\)\{0,1\}:/d" "$config"
  case $value in
    inf) echo "rlimit_${limit}_type: INF" >> "$config" ;;
    *[!0-9]*|'') echo "nsjail-goat: $name must be a number or inf, not '$value'" >&2; exit 1 ;;
    *) echo "rlimit_${limit}: $value" >> "$config" ;;
  esac
done

bind() {
  # bind SRC DST RW
  case $1$2 in
    *'"'*|*'\'*) echo "nsjail-goat: refusing to bind '$1'" >&2; exit 1 ;;
  esac
  printf 'mount {\n    src: "%s"\n    dst: "%s"\n    is_bind: true\n    rw: %s\n}\n' "$1" "$2" "$3" >> "$config"
}

old_ifs=$IFS
IFS=:
for dir in $(setting NSJAIL_RW_BINDS); do
  case $dir in
    /*) [ -d "$dir" ] || { echo "nsjail-goat: NSJAIL_RW_BINDS: $dir is not a directory" >&2; exit 1; } ;;
    *) echo "nsjail-goat: NSJAIL_RW_BINDS: $dir is not an absolute path" >&2; exit 1 ;;
  esac
  bind "$dir" "$dir" true
done
IFS=$old_ifs

if [ -d /root/.duckdb/extensions ]; then
  bind /root/.duckdb/extensions /tmp/.duckdb/extensions false
fi

exec /bin/nsjail "$@"
