/**
 * The large pointer the tour moves over the page while it shows an example:
 * an arrow, a ring when it presses, the library item it carries, a short hint
 * such as "Right-click", and the connection it is drawing.
 */
import { cn } from '@/lib/utils';
import type { PointerState } from '@/features/tutorial/practice';

export function TourPointer({ pointer }: { pointer: PointerState }) {
  const { x, y, pressed, carrying, hint, lineFrom } = pointer;
  return (
    <div data-tour-pointer-layer="" aria-hidden="true" style={{ position: 'fixed', inset: 0, pointerEvents: 'none', zIndex: 110 }}>
      {lineFrom ? (
        <svg width="100%" height="100%" style={{ position: 'absolute', inset: 0 }}>
          <line
            x1={lineFrom.x}
            y1={lineFrom.y}
            x2={x}
            y2={y}
            className="stroke-primary"
            strokeWidth={3}
            strokeDasharray="8 6"
            strokeLinecap="round"
          />
          <circle cx={lineFrom.x} cy={lineFrom.y} r={6} className="fill-primary" />
        </svg>
      ) : null}
      {carrying ? (
        <div
          data-tour-carrying=""
          className="absolute rounded-lg border-2 border-primary bg-card px-4 py-2.5 text-sm font-semibold text-card-foreground shadow-2xl"
          style={{ left: x + 18, top: y + 14, opacity: 0.95 }}
        >
          {carrying}
        </div>
      ) : null}
      <div className="absolute" style={{ left: x, top: y }}>
        <span
          className={cn(
            'absolute -left-5 -top-5 h-10 w-10 rounded-full border-4 border-primary/70 bg-primary/20 transition-transform duration-150',
            pressed ? 'scale-100' : 'scale-0',
          )}
        />
        <svg data-tour-demo-pointer="" width="34" height="42" viewBox="0 0 14 18" className="absolute -left-0.5 -top-0.5 drop-shadow-lg">
          <path
            d="M1 1 L1 14 L4.5 10.5 L7 16.5 L9.2 15.6 L6.8 9.8 L12 9.8 Z"
            fill="white"
            stroke="black"
            strokeWidth="1.1"
            strokeLinejoin="round"
          />
        </svg>
        {hint ? (
          <span className="absolute left-9 top-7 whitespace-nowrap rounded-md bg-primary px-2 py-1 text-xs font-semibold text-primary-foreground shadow-lg">
            {hint}
          </span>
        ) : null}
      </div>
    </div>
  );
}
