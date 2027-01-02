// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Archive screen, where the UI opens once signed in (S1): every
// performance, newest added first or by the date performed (#162), searched by
// title and performer, filtered by state and library, and paged (ARC-1). While
// it is empty, the steps that fill it stand there instead (FirstSteps, ARC-2).
// Each performance has its own page at archive/<id> (PerformanceView, ARC-3 to
// ARC-5), and its chapter editor at archive/<id>/editor (ChapterEditor, SET-4
// to SET-7). Beside the list, at archive/subscriptions, are the subscriptions
// that add to it (SubscriptionsView, CFG-1). Long titles wrap rather than hide
// (ARC-6).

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
import {
  activityJobPath,
  ARCHIVE_SUBSCRIPTIONS,
  archiveEditorOf,
  archivePerformanceOf,
  archivePerformancePath,
  archiveSubscriptionOf,
} from "../../router/routes";
import { useFetch } from "../../session/http";
import { Page } from "../../shell/Page";
import { SectionLinks } from "../../shell/SectionLinks";
import { Time } from "../../components/Time";
import { isFiltered, listPerformances, NO_FILTERS, type Filters } from "./calls";
import { ChapterEditor } from "./editor/ChapterEditor";
import { ConnectPlayerHint, FirstSteps } from "./FirstSteps";
import { useHasPlayer } from "./has-player";
import { attentionText, dateText, durationText, performanceTitle, stateName, STATES, useOnDenied } from "./performances";
import { PerformanceView } from "./PerformanceView";
import { SubscriptionsView } from "./subscriptions/SubscriptionsView";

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
  return <Tabs subscriptions={path === ARCHIVE_SUBSCRIPTIONS || archiveSubscriptionOf(path) !== null} />;
}

// The Archive's two tabs (CFG-1): the recordings it holds, and the
// subscriptions that add to it.
function Tabs({ subscriptions }: { subscriptions: boolean }) {
  const { changes } = useRouter();
  // On arriving, the page's heading takes the focus (Page.tsx), and on moving to
  // the recordings too. On moving to the subscriptions theirs does, so that the
  // tab is announced (UI-3): this effect runs after the page's.
  const heading = useRef<HTMLHeadingElement>(null);
  const arrived = useRef(changes);
  useEffect(() => {
    if (changes !== arrived.current) heading.current?.focus();
  }, [changes]);
  return (
    <Page title="Archive" documentTitle={subscriptions ? "Subscriptions - Archive" : "Archive"} className="archive">
      <nav className="section-nav" aria-label="Archive sections">
        <SectionLinks
          links={[
            { to: "archive", title: "Recordings", current: !subscriptions },
            { to: ARCHIVE_SUBSCRIPTIONS, title: "Subscriptions", current: subscriptions },
          ]}
        />
      </nav>
      {subscriptions ? (
        <section className="archive-section archive-subscriptions" aria-labelledby="archive-subscriptions-heading">
          <h2 id="archive-subscriptions-heading" ref={heading} tabIndex={-1}>
            Subscriptions
          </h2>
          <SubscriptionsView />
        </section>
      ) : (
        <PerformanceList />
      )}
    </Page>
  );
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
  const hasPlayer = useHasPlayer();
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [search, setSearch] = useState("");
  const [shown, setShown] = useState<Shown | null>(null);
  const [error, setError] = useState<ErrorResponse | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [moreError, setMoreError] = useState<ErrorResponse | null>(null);
  // The filters stay once the user has opened the deleted performances with them.
  const [filtersOpened, setFiltersOpened] = useState(false);
  const list = useRef<HTMLElement>(null);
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

  // Nothing in the archive, and no filter that could be the reason.
  const empty = shown !== null && shown.rows.length === 0 && !isFiltered(shown.filters);

  const showDeleted = () => {
    setFiltersOpened(true);
    setFilters((before) => ({ ...before, states: ["deleted"] }));
    // The button pressed goes with the steps: the list takes the focus.
    list.current?.focus();
  };

  return (
    <>
      {/* An empty archive has nothing to filter. Until the first answer it is
          not known to be empty, and filters that came and went would only flash. */}
      {(filtersOpened || (shown === null ? error !== null : !empty)) && (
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
      )}
      {error && shown !== null && (
        <ErrorSummary title={`The archive could not be refreshed. ${error.message}`} />
      )}
      {shown !== null && !empty && hasPlayer === false && <ConnectPlayerHint />}
      <section
        ref={list}
        tabIndex={-1}
        className="archive-list"
        aria-label="Performances"
        aria-busy={loading || undefined}
      >
        {empty && libraries.kind !== "loading" ? (
          <FirstSteps
            hasLibrary={libraries.kind === "loaded" ? libraryList.length > 0 : null}
            hasPlayer={hasPlayer}
            onShowDeleted={showDeleted}
          />
        ) : (
          <DataTable
            caption={(SORTS.find((s) => s.value === filters.sort) ?? SORTS[0]).caption}
            columns={COLUMNS}
            rows={shown?.rows ?? []}
            rowKey={(row) => row.id}
            empty={<Empty loaded={shown !== null && !empty} error={error} />}
          />
        )}
        {moreError && <ErrorSummary title={`Could not load more performances. ${moreError.message}`} />}
        {shown !== null && shown.nextCursor !== null && !loading && (
          <button type="button" onClick={() => void loadMore()} disabled={loadingMore} aria-busy={loadingMore || undefined}>
            Show more performances
          </button>
        )}
      </section>
    </>
  );
}

function Empty({ loaded, error }: { loaded: boolean; error: ErrorResponse | null }) {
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
  return "No performances match these filters.";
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
  {
    key: "performer",
    header: "Performer",
    cell: (row) => (row.performer === null ? <None /> : <span className="data-table-name">{row.performer}</span>),
  },
  { key: "date", header: "Date", cell: (row) => dateText(row.performed_on) ?? <None /> },
  { key: "duration", header: "Duration", cell: (row) => durationText(row.duration_ms) ?? <None />, numeric: true },
  { key: "state", header: "State", cell: (row) => <StateCell row={row} /> },
  { key: "library", header: "Library", cell: (row) => <span className="data-table-name">{row.library.name}</span> },
  { key: "added", header: "Added", cell: (row) => <Time value={row.created_at} /> },
];
