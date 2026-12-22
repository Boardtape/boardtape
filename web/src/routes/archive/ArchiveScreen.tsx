// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Archive screen, where the UI opens once signed in (S1): every
// performance, newest added first or by the date performed (#162), searched by
// title and performer, filtered by state and library, and paged (ARC-1), with
// what to do when it is empty
// (ARC-2). Each performance has its own page at archive/<id>
// (PerformanceView, ARC-3 to ARC-5), and its chapter editor at
// archive/<id>/editor (ChapterEditor, SET-4 to SET-7). Long titles wrap
// rather than hide (ARC-6).

import "./archive.css";

import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";

import type { ErrorResponse, PerformanceSort, PerformanceSummary } from "../../api/schema";
import { DataTable, type Column } from "../../components/DataTable";
import { ErrorSummary } from "../../components/FormField";
import { StatusBadge } from "../../components/StatusBadge";
import { useLibraries } from "../../lib/libraries";
import { LibraryPicker } from "../../lib/LibraryPicker";
import { useRouter } from "../../router/context";
import { Link } from "../../router/router";
import { activityJobPath, archiveEditorOf, archivePerformanceOf, archivePerformancePath } from "../../router/routes";
import { insideHomeAssistant } from "../../lib/home-assistant";
import { useFetch } from "../../session/http";
import { Page } from "../../shell/Page";
import { Time } from "../../components/Time";
import { isFiltered, listPerformances, NO_FILTERS, type Filters } from "./calls";
import { ChapterEditor } from "./editor/ChapterEditor";
import { attentionText, dateText, durationText, performanceTitle, stateName, STATES, useOnDenied } from "./performances";
import { PerformanceView } from "./PerformanceView";

// How long the search waits for typing to pause before it asks the server.
export const SEARCH_DELAY_MS = 300;

// The orders the list offers, and what its caption says of each.
const SORTS: { value: PerformanceSort; label: string; caption: string }[] = [
  { value: "added", label: "Date added", caption: "Performances, newest added first" },
  {
    value: "performed",
    label: "Date performed",
    caption: "Performances, newest performed first, then those with no date",
  },
];

export function ArchiveScreen() {
  const { path } = useRouter();
  const id = archivePerformanceOf(path);
  if (id !== null) return <PerformanceView key={id} id={id} />;
  const edited = archiveEditorOf(path);
  if (edited !== null) return <ChapterEditor key={edited} performanceId={edited} />;
  return <PerformanceList />;
}

interface Shown {
  // The filters these rows are for.
  filters: Filters;
  rows: PerformanceSummary[];
  nextCursor: string | null;
}

function PerformanceList() {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const libraries = useLibraries();
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [search, setSearch] = useState("");
  const [shown, setShown] = useState<Shown | null>(null);
  const [error, setError] = useState<ErrorResponse | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [moreError, setMoreError] = useState<ErrorResponse | null>(null);
  // Only the latest request's answer is shown.
  const latest = useRef(0);

  // The search follows the typing once it pauses.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setFilters((before) => (before.search === search ? before : { ...before, search }));
    }, SEARCH_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [search]);

  // The first page, again whenever the filters change.
  useEffect(() => {
    const request = ++latest.current;
    void listPerformances(fetchFn, filters).then((result) => {
      if (request !== latest.current) return;
      if (result.ok) {
        setShown({ filters, rows: result.data.items, nextCursor: result.data.next_cursor });
        setError(null);
        setMoreError(null);
      } else if (result.denied) {
        onDenied();
      } else {
        setError(result.error);
      }
    });
  }, [fetchFn, filters, onDenied]);

  const loadMore = async () => {
    if (!shown || shown.nextCursor === null) return;
    const request = latest.current;
    setLoadingMore(true);
    const result = await listPerformances(fetchFn, shown.filters, { cursor: shown.nextCursor });
    setLoadingMore(false);
    if (request !== latest.current) return;
    if (result.ok) {
      const known = new Set(shown.rows.map((row) => row.id));
      const added = result.data.items.filter((row) => !known.has(row.id));
      setShown({ ...shown, rows: [...shown.rows, ...added], nextCursor: result.data.next_cursor });
      setMoreError(null);
    } else if (result.denied) {
      onDenied();
    } else {
      setMoreError(result.error);
    }
  };

  const loading = shown === null || shown.filters !== filters;
  const libraryList = libraries.kind === "loaded" ? libraries.libraries : [];

  return (
    <Page title="Archive" className="archive">
      <ListFilters
        filters={filters}
        search={search}
        onSearch={setSearch}
        onChange={setFilters}
        onClear={() => {
          setSearch("");
          setFilters((before) => ({ ...NO_FILTERS, sort: before.sort }));
        }}
        libraryPicker={
          <LibraryPicker
            id="archive-library"
            label="Library"
            any="All libraries"
            libraries={libraryList}
            value={filters.libraryId}
            onChange={(libraryId) => setFilters((before) => ({ ...before, libraryId }))}
          />
        }
      />
      {error && shown !== null && (
        <ErrorSummary title={`The archive could not be refreshed. ${error.message}`} />
      )}
      <section className="archive-list" aria-label="Performances" aria-busy={loading || undefined}>
        <DataTable
          caption={(SORTS.find((s) => s.value === filters.sort) ?? SORTS[0]).caption}
          columns={COLUMNS}
          rows={shown?.rows ?? []}
          rowKey={(row) => row.id}
          empty={<Empty loaded={shown !== null} error={error} filtered={isFiltered(shown?.filters ?? filters)} />}
        />
        {moreError && <ErrorSummary title={`Could not load more performances. ${moreError.message}`} />}
        {shown !== null && shown.nextCursor !== null && !loading && (
          <button type="button" onClick={() => void loadMore()} disabled={loadingMore} aria-busy={loadingMore || undefined}>
            Show more performances
          </button>
        )}
      </section>
    </Page>
  );
}

function Empty({ loaded, error, filtered }: { loaded: boolean; error: ErrorResponse | null; filtered: boolean }) {
  if (!loaded) {
    return error ? (
      <>
        The archive could not be loaded. {error.message}
        {error.hint && ` ${error.hint}`}
      </>
    ) : (
      "Loading the archive."
    );
  }
  if (filtered) return "No performances match these filters.";
  // ARC-2: an empty archive says how to fill it.
  return (
    <div className="archive-empty">
      <p>
        <strong>The archive is empty.</strong>
      </p>
      <p>
        Add a recording on the <Link to="ingest">Ingest screen</Link>: paste a link to it, and Boardtape downloads,
        tags and publishes it to your library. It appears here as soon as it is added.
      </p>
      {/* Inside Home Assistant there is no shell to run import-dir in (HA-2):
          the app's import root is Home Assistant's share folder. */}
      {insideHomeAssistant() ? (
        <p className="archive-empty-import">
          Recordings you already have can be imported: put the <code>.m4a</code> files, named{" "}
          <code>Title [id].m4a</code> as yt-dlp names them, in Home Assistant&apos;s <code>share</code> folder, or a
          folder in it, for example with the Samba share app, and import them on the Ingest screen.
        </p>
      ) : (
        <p className="archive-empty-import">
          Recordings you already have can be imported: put the <code>.m4a</code> files, named{" "}
          <code>Title [id].m4a</code> as yt-dlp names them, in an import root, and run <code>boardtape import-dir</code>{" "}
          with the folder and the library, or import them on the Ingest screen.
        </p>
      )}
    </div>
  );
}

function ListFilters({
  filters,
  search,
  onSearch,
  onChange,
  onClear,
  libraryPicker,
}: {
  filters: Filters;
  search: string;
  onSearch(value: string): void;
  onChange(update: (before: Filters) => Filters): void;
  onClear(): void;
  libraryPicker: ReactNode;
}) {
  const toggle = (state: (typeof STATES)[number], on: boolean) =>
    onChange((before) => {
      const states = on ? [...before.states, state] : before.states.filter((s) => s !== state);
      return { ...before, states: STATES.filter((s) => states.includes(s)) };
    });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    onChange((before) => (before.search === search ? before : { ...before, search }));
  };
  return (
    <form className="archive-filters" role="search" aria-label="Search and filter the performances" onSubmit={submit}>
      <div className="field archive-search">
        <label htmlFor="archive-search">Search titles and performers</label>
        <input
          id="archive-search"
          type="search"
          value={search}
          maxLength={200}
          autoComplete="off"
          onChange={(event) => onSearch(event.currentTarget.value)}
        />
      </div>
      <fieldset>
        <legend>State</legend>
        <p className="archive-filters-hint">None chosen shows every state but Deleted.</p>
        <div className="archive-filters-options">
          {STATES.map((state) => (
            <label key={state} className="archive-check">
              <input
                type="checkbox"
                checked={filters.states.includes(state)}
                onChange={(event) => toggle(state, event.currentTarget.checked)}
              />
              {stateName(state).label}
            </label>
          ))}
        </div>
      </fieldset>
      {libraryPicker}
      <div className="field archive-sort">
        <label htmlFor="archive-sort">Sort by</label>
        <select
          id="archive-sort"
          value={filters.sort}
          onChange={(event) => {
            const sort = event.currentTarget.value as PerformanceSort;
            onChange((before) => ({ ...before, sort }));
          }}
        >
          {SORTS.map((s) => (
            <option key={s.value} value={s.value}>
              {s.label}
            </option>
          ))}
        </select>
      </div>
      {(isFiltered(filters) || search.trim() !== "") && (
        <button type="button" onClick={onClear}>
          Clear the search and filters
        </button>
      )}
    </form>
  );
}

function StateCell({ row }: { row: PerformanceSummary }) {
  const name = stateName(row.state);
  return (
    <span className="archive-state">
      <StatusBadge tone={name.tone}>{name.label}</StatusBadge>
      {row.attention && (
        <span className="archive-state-note">
          {attentionText(row.attention)}: <Link to={activityJobPath(row.attention.job_id)}>job {row.attention.job_id}</Link>
        </span>
      )}
    </span>
  );
}

function None({ children = "Not known" }: { children?: string }) {
  return <span className="archive-none">{children}</span>;
}

const COLUMNS: Column<PerformanceSummary>[] = [
  {
    key: "title",
    header: "Title",
    cell: (row) => <Link to={archivePerformancePath(row.id)}>{performanceTitle(row)}</Link>,
  },
  { key: "performer", header: "Performer", cell: (row) => row.performer ?? <None /> },
  { key: "date", header: "Date", cell: (row) => dateText(row.performed_on) ?? <None /> },
  { key: "duration", header: "Duration", cell: (row) => durationText(row.duration_ms) ?? <None />, numeric: true },
  { key: "state", header: "State", cell: (row) => <StateCell row={row} /> },
  { key: "library", header: "Library", cell: (row) => row.library.name },
  { key: "added", header: "Added", cell: (row) => <Time value={row.created_at} /> },
];
