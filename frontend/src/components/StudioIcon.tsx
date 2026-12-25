import React from 'react';

const iconPaths = {
  menu: 'M3 6h18M3 12h18M3 18h18',
  home: 'M3 10.5 12 3l9 7.5V21h-6v-7H9v7H3z',
  repo: 'M5 3h13a2 2 0 0 1 2 2v15H7a3 3 0 0 1-3-3V5a2 2 0 0 1 1-2z M4 17a3 3 0 0 1 3-3h13 M9 3v8l2.5-1.5L14 11V3',
  book: 'M3 5c4-1 6-1 9 1 3-2 5-2 9-1v14c-4-1-6-1-9 1-3-2-5-2-9-1z M12 6v14',
  graph: 'M6 3v12a4 4 0 0 0 4 4h3 M6 10h8a4 4 0 0 0 4-4V4 M3.5 3h5 M15.5 3h5 M13 16.5v5',
  settings: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z M9 3h6l.7 3 2.5 1.5 2.8-.8 2 4-2.3 2 .1 2.8 2 2-2 3.5-3-.8-2.4 1.3-.7 2.5H9l-.7-2.8-2.5-1.4-2.8.8-2-4 2.3-2-.1-2.8-2-2 2-3.5 3 .8 2.4-1.3z',
  plus: 'M12 5v14M5 12h14',
  chevron: 'm6 9 6 6 6-6',
  arrow: 'M4 12h15m-6-6 6 6-6 6',
  inbox: 'M3 5h18v14H3z M3 13h5l2 3h4l2-3h5',
  trace: 'M3 12h4l3-8 4 16 3-8h4',
  terminal: 'm4 6 6 6-6 6 M12 18h8',
  search: 'M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13z M15.5 15.5 21 21',
  connect: 'M8 3v5m8-5v5 M5 8h14v3a7 7 0 0 1-7 7v3 M5 8h14',
} as const;

export type StudioIconName = keyof typeof iconPaths;

export function StudioIcon({ name, size = 16 }: { name: StudioIconName; size?: number }) {
  return (
    <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d={iconPaths[name]} />
    </svg>
  );
}

