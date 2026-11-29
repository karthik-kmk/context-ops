import { useLayoutEffect, useState } from "react";

import { isThemePreference, readThemePreference, themeStorageKey } from "../shared/theme";

export function ThemeSelect() {
  const [preference, setPreference] = useState(readThemePreference);

  useLayoutEffect(() => {
    const system = window.matchMedia("(prefers-color-scheme: dark)");
    function applyTheme() {
      document.documentElement.dataset.theme =
        preference === "system" ? (system.matches ? "dark" : "light") : preference;
    }

    applyTheme();
    if (preference === "system") {
      system.addEventListener("change", applyTheme);
      return () => system.removeEventListener("change", applyTheme);
    }
  }, [preference]);

  return (
    <label className="theme-control">
      <span>Theme</span>
      <select
        value={preference}
        onChange={(event) => {
          const next = event.currentTarget.value;
          if (!isThemePreference(next)) return;
          setPreference(next);
          try {
            localStorage.setItem(themeStorageKey, next);
          } catch {
            // The current tab can still apply the selected theme.
          }
        }}
      >
        <option value="system">System</option>
        <option value="light">Light</option>
        <option value="dark">Dark</option>
      </select>
    </label>
  );
}
