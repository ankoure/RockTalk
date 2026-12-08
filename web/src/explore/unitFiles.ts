// The static files beside a release's tile archive (docs/tile_schema.md,
// rocktalk/publish/tile_schema.py): what the popup shows of a unit, with no API call
// and no sign-in. Public, like the tiles; CloudFront serves them from S3.
//
//   datasets.json          every map in the archive, by dataset_id
//   units/<dataset>.json   a map's units, by the polygons' unit_code
//   vocab.json             the schema's fields, values and GeoMaterial names
//
// An archive built before them has none (404, or 403 from CloudFront, which
// may read tiles/* but not list it): the popup asks /features/at instead.

/** A map, in datasets.json. */
import type { PlacesFile } from './places';

export interface DatasetEntry {
  title?: string;
  authors?: string;
  publisher?: string;
  series?: string;
  publication_date?: string;
  classification?: string;
  minzoom?: number;
  feature_count?: number;
  /** The scale as the source states it ("1:24,000"). */
  source_map_scale?: string;
  scale_denominator?: number;
  /** The schema's form: "1:24K". */
  map_scale?: string;
  quadname?: string;
  website_url?: string;
  citation?: string;
  /** Its bounding box: west, south, east, north. */
  extent?: [number, number, number, number];
  /** Whether its units file has descriptions; where not, its terms keep
   *  them behind the sign-in (#182). */
  text_public: boolean;
}

export interface Measure { text?: string; min_ft?: number; max_ft?: number }

/** A unit, in its map's units file. */
export interface UnitEntry {
  name?: string;
  full_name?: string;
  age_text?: string;
  lithology_text?: string;
  /** Its GeMS GeoMaterial term. */
  geomaterial?: string;
  description?: string;
  description_source?: string;
  /** A neighbouring map's description, where this map has none (#224). */
  description_from?: { dataset_id: string; label: string; unit_code_norm: string };
  /** Every value of each field its text mentions. */
  mentions?: Record<string, string[]>;
  thickness?: Measure[];
  clasts?: Measure[];
  fields_source?: string;
  /** The same unit on neighbouring maps (#222). */
  group?: { id: number; datasets: string[] };
}

export interface Vocab {
  schema_version: number;
  fields_source: string;
  fields: Record<string, { label: string; where: 'polygon' | 'units'; values?: Record<string, string[]>;
                           applies_to?: string; note?: string }>;
  geomaterial: Record<string, string>;
}

type Fetch = (url: string) => Promise<Response>;

/** The directory of a tile archive's URL, where its files sit. */
export function filesBase(tilesUrl: string): string {
  return tilesUrl.slice(0, tilesUrl.lastIndexOf('/') + 1);
}

/** Loads and keeps the files of one archive. Each is fetched once. */
export class UnitFiles {
  private readonly base: string;
  private readonly fetchFn: Fetch;
  private readonly cache = new Map<string, Promise<unknown>>();

  constructor(tilesUrl: string, fetchFn: Fetch = (u) => fetch(u)) {
    this.base = filesBase(tilesUrl);
    this.fetchFn = fetchFn;
  }

  /** Every map, or null for an archive built before the files. */
  async datasets(): Promise<Record<string, DatasetEntry> | null> {
    const f = await this.get<{ datasets: Record<string, DatasetEntry> }>('datasets.json');
    return f ? f.datasets : null;
  }

  /** A map's units by unit_code; empty if it has none. */
  async units(datasetId: string): Promise<Record<string, UnitEntry>> {
    const f = await this.get<{ units: Record<string, UnitEntry> }>(`units/${encodeURIComponent(datasetId)}.json`);
    return f ? f.units : {};
  }

  /** The place names "Go to a place" matches (places.ts), or null for an
   *  archive built without them. */
  places(): Promise<PlacesFile | null> {
    return this.get<PlacesFile>('places.json');
  }

  vocab(): Promise<Vocab | null> {
    return this.get<Vocab>('vocab.json');
  }

  private get<T>(name: string): Promise<T | null> {
    let p = this.cache.get(name) as Promise<T | null> | undefined;
    if (!p) {
      p = (async () => {
        const r = await this.fetchFn(this.base + name);
        if (r.status === 404 || r.status === 403) return null;
        if (!r.ok) throw new Error(`${name}: ${r.status} ${r.statusText}`.trim());
        return await r.json() as T;
      })();
      // A failure (offline, say) isn't kept: the next click tries again.
      p.catch(() => this.cache.delete(name));
      this.cache.set(name, p);
    }
    return p;
  }
}

/** What a click shows of one map: the top polygon's tile fields, its map
 *  and its unit. */
export interface TileItem {
  datasetId: string;
  unitCode: string | null;
  props: Record<string, unknown>;
  dataset: DatasetEntry | null;
  unit: UnitEntry | null;
}

/** The maps under a click, top polygon first, one item each. Null for an
 *  archive without the files. */
export async function tileItems(files: UnitFiles, polys: { properties: Record<string, unknown> }[]
                                ): Promise<TileItem[] | null> {
  const datasets = await files.datasets();
  if (!datasets) return null;
  const seen = new Set<string>();
  const top = polys.filter((f) => {
    const id = String(f.properties.dataset_id);
    return !seen.has(id) && !!seen.add(id);
  });
  return Promise.all(top.map(async (f) => {
    const datasetId = String(f.properties.dataset_id);
    const code = f.properties.unit_code;
    const unitCode = code == null || code === '' ? null : String(code);
    const units = unitCode == null ? {} : await files.units(datasetId);
    return { datasetId, unitCode, props: f.properties, dataset: datasets[datasetId] ?? null,
             unit: (unitCode != null && units[unitCode]) || null };
  }));
}

/** "10–30 ft", "≥ 50 ft", "75 ft". */
export function feetText(lo: unknown, hi: unknown): string {
  const n = (v: unknown) => (typeof v === 'number' ? v : v == null || v === '' ? null : Number(v));
  const a = n(lo), b = n(hi);
  const f = (x: number) => x.toLocaleString(undefined, { maximumFractionDigits: 1 });
  if (a != null && b != null && a !== b) return `${f(a)}–${f(b)} ft`;
  if (a != null && b == null) return `≥ ${f(a)} ft`;
  const x = b ?? a;
  return x == null ? '' : `${f(x)} ft`;
}
