const paths = {
  logo: "M2.5 20 12 3.5 21.5 20H2.5Zm5.5 0 7-12",
  inbox: "M3 4.5h18v15H3zM3 6l9 7 9-7",
  grid: "M3.5 3.5h6v6h-6zm11 0h6v6h-6zm-11 11h6v6h-6zm11 0h6v6h-6z",
  folder: "M3 6h7l2 2h9v11H3z",
  layers: "m12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5",
  sun: "M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19m0-14-1.5 1.5m-11 11L5 19M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0Z",
  moon: "M20.5 15A9 9 0 0 1 9 3.5 9 9 0 1 0 20.5 15Z",
  refresh: "M20 10h-5m5 0V5m0 5a8 8 0 1 0-1 8",
  search: "M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0Zm-2 4 6 6",
  help: "M9 8a3 3 0 1 1 4 2.8c-1 .4-1 1.2-1 2.2m0 3v.1M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z",
  inspect: "M3 9V3h6m6 0h6v6m0 6v6h-6m-6 0H3v-6m6-6h6v6H9z",
  compare: "M3 5h18v14H3zm9 0v14",
  wipe: "M8 5H3v14h5m8-14h5v14h-5M12 3v18m-4-11-2 2 2 2m8-4 2 2-2 2",
  whole: "M3 8V3h5m8 0h5v5m0 8v5h-5m-8 0H3v-5m0 5 5-5M21 3l-5 5",
  frame: "M3 8V3h5m8 0h5v5m0 8v5h-5m-8 0H3v-5m4-4h10v5H7z",
  pin: "M12 22s6-8 6-13a6 6 0 0 0-12 0c0 5 6 13 6 13Zm2-13a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z",
  pixels: "M3 4h18v16H3zm4 5 2-2v10m6-8 2-2v10m-5-6v.1m0 3v.1",
  face: "M3 8V3h5m8 0h5v5m0 8v5h-5m-8 0H3v-5m5-6v.1m8 0v.1m-7 4q3 3 6 0",
  fft: "M2 12h3m2-5v10m3-8v6m3-12v18m3-13v8m3-6v4m2-2h1",
  download: "M12 3v12m-4-4 4 4 4-4M4 16v5h16v-5",
  anchor: "M12 7v14m-5-9h10M4 14a8 7 0 0 0 16 0m-16 0 3 2m13-2-3 2M14 5a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z",
  copy: "M8 8h12v12H8zm8-4H4v12",
  drawer: "M3 5h18v14H3zm11 0v14m-7-4 3-3-3-3",
  check: "m5 12 4 4 10-10",
  close: "m6 6 12 12M6 18 18 6",
  star: "m12 3 2.8 5.7 6.2.9-4.5 4.4 1 6.2-5.5-3-5.5 3 1-6.2L3 9.6l6.2-.9L12 3Z",
  settings: "M9 4h6l1 3 3 1v6l-3 1-1 4H9l-1-4-3-1V8l3-1 1-3Zm6 8a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z",
  arrow: "M4 12h15m-6-6 6 6-6 6",
  plus: "M12 5v14M5 12h14",
  tag: "M3 3h8l10 10-8 8L3 11zm4 4v.1",
  eye: "M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6S2 12 2 12Zm13 0a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z",
} as const;

export function Icon({ name, size = 17 }: { name: keyof typeof paths; size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d={paths[name]} /></svg>;
}
