/**
 * A collapsible group in the sidebar palette, with an optional filter box.
 * Presentational only: open state, filter text and match count come from props,
 * and the group does not filter its children itself.
 */
import React from 'react';
import { ChevronDown, ChevronRight, Search } from 'lucide-react';
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

/** Above this many entries a palette group shows a filter box. */
export const PALETTE_FILTER_THRESHOLD = 5;

type PaletteGroupProps = {
  title: string;
  count: number;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  actionLabel: string;
  onAction: () => void;
  filter: string;
  onFilterChange: (value: string) => void;
  matchCount: number;
  children: React.ReactNode;
};

/**
 * A collapsible palette group with a header action and a filter once it grows long.
 * The caller filters `children` and passes `matchCount`, which is used only to
 * show the "no match" message.
 */
export function PaletteGroup({
  title, count, open, onOpenChange, actionLabel, onAction, filter, onFilterChange, matchCount, children,
}: PaletteGroupProps) {
  const query = filter.trim();
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <button
          type="button"
          className="flex items-center gap-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground hover:text-foreground"
          aria-expanded={open}
          onClick={() => onOpenChange(!open)}
        >
          {open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
          {title}
          {count > 0 && <span className="font-normal normal-case">({count})</span>}
        </button>
        <Button type="button" variant="ghost" size="sm" className="h-7 px-2 text-[11px]" onClick={onAction}>
          {actionLabel}
        </Button>
      </div>
      {open && (
        <>
          {count > PALETTE_FILTER_THRESHOLD && (
            <div className="relative">
              <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                aria-label={`Filter ${title.toLowerCase()}`}
                value={filter}
                onChange={(event) => onFilterChange(event.target.value)}
                placeholder={`Filter ${title.toLowerCase()}`}
                className="h-8 pl-7 text-xs"
              />
            </div>
          )}
          {count > PALETTE_FILTER_THRESHOLD && query && matchCount === 0 && (
            <p className="px-1 text-xs text-muted-foreground">No {title.toLowerCase()} match “{query}”.</p>
          )}
          <div className="space-y-1">{children}</div>
        </>
      )}
    </div>
  );
}
