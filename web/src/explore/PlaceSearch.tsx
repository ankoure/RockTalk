// "Go to a place": the field that moves the map to a town, a county, a
// state, a quadrangle, a map by its title, or coordinates. It asks nothing of
// the API and needs no account: the names are matched here (places.ts).

import { useEffect, useId, useMemo, useRef, useState } from 'react';

import { areaText, bboxAreaKm2 } from '../reports/format';
import { Gazetteer, KIND_LABEL, searchPlaces, type Place } from './places';
import type { DatasetEntry, UnitFiles } from './unitFiles';

const EXAMPLE = '44.26, -72.58';

/** The gazetteer: asked for when the field is first used, not with the page. */
type Names =
  | { status: 'idle' | 'loading' | 'missing' | 'failed' }
  | { status: 'ready'; gazetteer: Gazetteer };

/** "Montpelier quadrangle", "Vermont", "This map’s extent": the place whose
 *  extent can be the box. */
const extentName = (p: Place) =>
  p.kind === 'quad' ? `${p.name} quadrangle` : p.kind === 'map' ? 'This map’s extent' : p.name;

export function PlaceSearch({ files, datasets, hidden, onGo, onShowMap, marked = false, onUnmark,
                              boxPlace = null, onUseBox, boxCapKm2 = null, only = null, onUnfilter }: {
  files: UnitFiles | null;
  /** Every map (datasets.json), for their titles. */
  datasets: Record<string, DatasetEntry> | null;
  /** Maps turned off under Maps. */
  hidden: ReadonlySet<string>;
  /** The maps its series filter leaves, where it is on, and the way to take it off. */
  only?: ReadonlySet<string> | null;
  onUnfilter?(): void;
  onGo(place: Place): void;
  onShowMap(datasetId: string): void;
  /** A place is marked on the map. Emptying the field takes the mark away,
   *  and the mark taken away elsewhere (Clear) empties the field. */
  marked?: boolean;
  onUnmark?(): void;
  /** The place gone to, while its extent can still become the box: a
   *  quadrangle, a map or a state. Going there only moved the view. */
  boxPlace?: Place | null;
  onUseBox?(place: Place): void;
  /** The largest box whose maps are listed, where the API says and no
   *  words are typed (a search in a box has no limit). */
  boxCapKm2?: number | null;
}) {
  const [text, setText] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [names, setNames] = useState<Names>({ status: 'idle' });
  // The map last gone to, while it is turned off: the field offers to turn it on.
  const [wentTo, setWentTo] = useState<string | null>(null);
  // Said to a screen reader once the map has moved: the list has closed by then.
  const [said, setSaid] = useState('');
  const listId = useId();
  const field = useRef<HTMLDivElement>(null);

  const load = () => {
    if (!files || (names.status !== 'idle' && names.status !== 'failed')) return;
    setNames({ status: 'loading' });
    files.places().then(
      (f) => setNames(f ? { status: 'ready', gazetteer: new Gazetteer(f) } : { status: 'missing' }),
      () => setNames({ status: 'failed' }));
  };
  const wasMarked = useRef(marked);
  useEffect(() => {
    if (wasMarked.current && !marked) { setText(''); setWentTo(null); }
    wasMarked.current = marked;
  }, [marked]);
  // A new archive has its own files.
  // A new archive has its own files. One that arrives while the field is in
  // use is asked for its names at once, not at the next key.
  const isOpen = useRef(open);
  isOpen.current = open;
  useEffect(() => {
    if (!files || !isOpen.current) { setNames({ status: 'idle' }); return; }
    let gone = false;
    setNames({ status: 'loading' });
    files.places().then(
      (f) => { if (!gone) setNames(f ? { status: 'ready', gazetteer: new Gazetteer(f) } : { status: 'missing' }); },
      () => { if (!gone) setNames({ status: 'failed' }); });
    return () => { gone = true; };
  }, [files]);

  const gazetteer = names.status === 'ready' ? names.gazetteer : null;
  const { places, more } = useMemo(() => searchPlaces(text, gazetteer, datasets), [text, gazetteer, datasets]);
  const typed = text.trim().length >= 2;
  // Until the map's files are known the names can't be asked for at all.
  const loading = names.status === 'loading' || (!files && names.status === 'idle');
  const placeArea = boxPlace?.box ? bboxAreaKm2(boxPlace.box) : 0;
  const tooLarge = !!boxCapKm2 && placeArea > boxCapKm2;
  const picked = Math.min(active, places.length - 1);

  const go = (p: Place | undefined) => {
    // "Go" with nothing matched: the list opens again, where the reason is.
    if (!p) { setOpen(true); return; }
    setSaid(`The map moved to ${p.name}.`);
    setText(p.kind === 'point' || !p.state || p.kind === 'state' ? p.name : `${p.name}, ${p.state}`);
    setOpen(false);
    setWentTo(p.kind === 'map' && p.datasetId ? p.datasetId : null);
    onGo(p);
  };

  const message = !typed
    ? `A town, county, state, quadrangle or map title, or coordinates such as ${EXAMPLE}.`
    : places.length ? ''
    : loading ? `Place names are still loading. Coordinates work now: ${EXAMPLE}`
    : `No place, quadrangle or map by that name. Coordinates work too: ${EXAMPLE}`;
  // Without the gazetteer the field still has the maps' titles and coordinates.
  const partial = names.status === 'failed' ? 'Place names couldn’t be loaded, so only map titles and coordinates are matched.'
    : names.status === 'missing' ? 'These map files have no place names, so only map titles and coordinates are matched.'
    : loading && places.length ? 'Loading place names…' : '';

  return <>
    <form className="tb-row tb-place" role="search" aria-label="Go to a place"
          onSubmit={(e) => { e.preventDefault(); go(places[picked]); }}>
      <div className="place-field" ref={field}
           onBlur={(e) => { if (!field.current?.contains(e.relatedTarget as Node | null)) setOpen(false); }}>
        <input type="search" role="combobox" aria-label="Go to a place" aria-autocomplete="list"
               aria-expanded={open} aria-controls={listId} autoComplete="off" spellCheck={false}
               aria-activedescendant={open && places.length ? `${listId}-${picked}` : undefined}
               placeholder="Go to a town, quadrangle or map" value={text}
               onFocus={() => { load(); setOpen(true); }}
               onChange={(e) => {
                 setText(e.target.value); setActive(0); setOpen(true); load(); setSaid('');
                 if (!e.target.value && marked) onUnmark?.();
               }}
               onKeyDown={(e) => {
                 if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                   e.preventDefault();
                   if (!open) { setOpen(true); return; }
                   const n = places.length;
                   if (n) setActive((picked + (e.key === 'ArrowDown' ? 1 : n - 1)) % n);
                 } else if (e.key === 'Escape' && open) {
                   e.stopPropagation();   // closes the list, not the map's popup
                   setOpen(false);
                 }
               }} />
        {open && (
          <div className="place-pop">
            {places.length > 0 && (
              <ul role="listbox" id={listId} aria-label="Places">
                {places.map((p, i) => (
                  <li key={`${p.kind}:${p.datasetId ?? `${p.name}:${p.state ?? ''}`}`} id={`${listId}-${i}`}
                      role="option" aria-selected={i === picked} className={i === picked ? 'active' : undefined}
                      // Before the field's blur, which would close the list under the click.
                      onMouseDown={(e) => e.preventDefault()}
                      onMouseEnter={() => setActive(i)} onClick={() => go(p)}>
                    <span className="place-name">
                      {p.name}{p.state && p.kind !== 'state' ? `, ${p.state}` : ''}
                    </span>
                    <span className="place-kind">
                      {KIND_LABEL[p.kind]}{p.note ? ` · ${p.note}` : ''}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            {message && <div className="place-note">{message}</div>}
            {more && <div className="place-note">More match. Add a state to narrow it, as in “Ashland, OR”.</div>}
            {partial && <div className="place-note">{partial}</div>}
          </div>
        )}
      </div>
      <button type="submit" className="secondary">Go</button>
      <span className="visually-hidden" role="status">
        {!open ? said : !typed ? '' : places.length
          ? `${places.length} ${places.length === 1 ? 'place' : 'places'}${more ? ', and more' : ''}. Arrow keys choose, Enter goes.`
          : message}
      </span>
    </form>
    {wentTo && hidden.has(wentTo) && (
      <div className="tb-row tb-help tb-place-note" role="status">
        <span>
          This map is turned off, so it isn’t drawn.{' '}
          <button type="button" className="link-button" onClick={() => onShowMap(wentTo)}>Turn it on</button>
        </span>
      </div>
    )}
    {wentTo && !hidden.has(wentTo) && only && !only.has(wentTo) && (
      <div className="tb-row tb-help tb-place-note" role="status">
        <span>
          This map isn’t drawn: the Maps filter leaves it out.{' '}
          <button type="button" className="link-button" onClick={onUnfilter}>Take the filter off</button>
        </span>
      </div>
    )}
    {boxPlace && onUseBox && (
      <div className="tb-row tb-help tb-place-note">
        <span>
          {tooLarge
            ? `${extentName(boxPlace)} is ${areaText(placeArea)}, too large to list here (over ${areaText(boxCapKm2!)})`
            : extentName(boxPlace)}{' · '}
          <button type="button" className="link-button" onClick={() => onUseBox(boxPlace)}>
            {tooLarge ? 'Use it anyway' : 'Use it as the box'}
          </button>
        </span>
      </div>
    )}
  </>;
}
