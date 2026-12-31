/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.10, §2.2, §2.3, layer D):
 * - Public surface of the ⌘K conversation search popover. Implementation lives under `impl/`.
 * - Consumes `features/chat` only through its `index.ts` to keep cross-feature boundaries clean.
 */
export {
  EMPTY_QUERY_LIMIT,
  SEARCH_RESULT_LIMIT,
  highlightSegments,
  searchViewModel,
  wholeMobeReference,
  type SearchActions,
  type SearchHighlightSegment,
  type SearchModelInput,
  type SearchResultItem,
  type SearchStatus,
  type SearchViewModel,
} from './impl/search-view-model';
export {
  useSearchController,
  type SearchController,
  type SearchControllerInput,
} from './impl/use-search-controller';
export { SearchView, type SearchViewProps } from './impl/SearchView';
export { MessageLookup, type LookupMemory } from './impl/MessageLookup';
