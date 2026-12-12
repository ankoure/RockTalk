#!/usr/bin/env bash
# Step 5: export the ingested maps as a Macrostrat map package, load it into a
# second, empty local database, and compare the two.
#
#   demo/macrostrat/roundtrip.sh                      # Arizona (azgs-*)
#   demo/macrostrat/roundtrip.sh cgs colorado_gems     # Colorado (cgs-*)
#
# Needs macrostrat.toml with [local] and [local-roundtrip] (see
# macrostrat.example.toml), both env_class = "local" on localhost.
set -euo pipefail
cd "$(dirname "$0")"

export MACROSTRAT_CONFIG="$PWD/macrostrat.toml" NO_COLOR=1 TERM=dumb COLUMNS=200
MACROSTRAT="${MACROSTRAT_BIN:-$PWD/../../../macrostrat/.venv/bin/macrostrat}"
CONTAINER=rocktalk-macrostrat-demo-db
PREFIX="${1:-azgs}"
PACKAGE="packages/${2:-arizona_gems}.gpkg"
LOG="cache/logs/_roundtrip-$PREFIX.log"
psql_db() { docker exec "$CONTAINER" psql -U macrostrat-admin -d "$1" -v ON_ERROR_STOP=1 "${@:2}"; }

mkdir -p packages cache/logs
"$MACROSTRAT" --env local maps export "$PACKAGE" "$PREFIX-*" --overwrite | tail -1

# A clean second database: drop, create, provision, load reference tables.
psql_db macrostrat -qc "DROP DATABASE IF EXISTS macrostrat_roundtrip WITH (FORCE)"
psql_db macrostrat -qc "CREATE DATABASE macrostrat_roundtrip"
"$MACROSTRAT" --env local-roundtrip schema provision > cache/provision-roundtrip.log 2>&1
(cd ../.. && uv run python demo/macrostrat/load_reference.py --database macrostrat_roundtrip > /dev/null)

M="$MACROSTRAT --env local-roundtrip"
{
  $M maps ingest "$PACKAGE" --on-conflict stop --yes
  $M maps process pipeline "$PREFIX-*"
  $M bounds build "$PREFIX-*"
  $M topo update --yes
} > "$LOG" 2>&1
grep -E "^Imported" "$LOG"

QUERY="
SELECT s.slug,
       (SELECT count(*) FROM maps.polygons p WHERE p.source_id = s.source_id) AS polygons,
       (SELECT count(*) FROM maps.lines p WHERE p.source_id = s.source_id) AS lines,
       (SELECT count(*) FROM maps.points p WHERE p.source_id = s.source_id) AS points,
       (SELECT count(*) FROM maps.legend l WHERE l.source_id = s.source_id) AS legend,
       (SELECT count(*) FROM maps.legend l WHERE l.source_id = s.source_id
           AND coalesce(btrim(l.descrip), '') <> '') AS described,
       (SELECT count(*) FROM maps.legend l WHERE l.source_id = s.source_id
           AND b_interval IS NOT NULL) AS aged,
       (SELECT count(*) FROM maps.legend l WHERE l.source_id = s.source_id
           AND cardinality(lith_ids) > 0) AS lith,
       (SELECT round(sum(st_area(geom::geography)) / 1e6) FROM maps.polygons p
         WHERE p.source_id = s.source_id) AS km2,
       s.name, s.ref_title, s.authors, s.ref_year, s.ref_source, s.url, s.scale,
       s.scale_denominator, s.license, s.is_finalized
  FROM maps.sources s WHERE s.slug LIKE '$PREFIX-%' ORDER BY 1"
psql_db macrostrat -AtF'|' -c "$QUERY" > cache/roundtrip_source.txt
psql_db macrostrat_roundtrip -AtF'|' -c "$QUERY" > cache/roundtrip_target.txt

if diff cache/roundtrip_source.txt cache/roundtrip_target.txt; then
  echo "round trip: $(wc -l < cache/roundtrip_target.txt) maps identical in counts, area and metadata"
  cut -d'|' -f1-9 cache/roundtrip_target.txt | column -t -s'|' \
    -N slug,polygons,lines,points,legend,described,aged,lith,km2
else
  echo "round trip: DIFFERENCES above" >&2
  exit 1
fi
