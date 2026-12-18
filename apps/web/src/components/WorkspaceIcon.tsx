const paths = {
  overview: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  chat: "M6 4h12a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3h-8l-6 3v-4a3 3 0 0 1-1-2V7a3 3 0 0 1 3-3Z M8 9h8 M8 13h5",
  inbox: "M3 13l3-9h12l3 9v6H3z M3 13h5l2 3h4l2-3h5",
  actions: "M8 5H5v16h14V5h-3 M8 3h8v4H8z M8 14l3 3 5-6",
  knowledge: "M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14",
  integrations: "M10 14a5 5 0 0 1 0-7l3-3a5 5 0 1 1 7 7l-2 2 M14 10a5 5 0 0 1 0 7l-3 3a5 5 0 1 1-7-7l2-2",
  employees: "M15 21v-2a6 6 0 0 0-12 0v2 M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M17 4a4 4 0 0 1 0 7 M18 14q4 2 3 7",
  logout: "M11 4H4v16h7 M10 12h11 M16 7l5 5-5 5",
  arrow: "M5 12h14 M13 6l6 6-6 6",
};

export function WorkspaceIcon({ name }: { name: keyof typeof paths }) {
  return <svg aria-hidden="true" focusable="false" width="19" height="19" viewBox="0 0 24 24"
    fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
    <path d={paths[name]} />
  </svg>;
}
