import { useLayoutEffect, useState, type ReactNode } from "react";
import { ChevronDown, Monitor, Moon, Sun } from "lucide-react";

export type Tone = "neutral" | "accent" | "success" | "warning" | "danger";

export function Badge({
  children,
  tone = "neutral",
  dot = false,
}: {
  children: ReactNode;
  tone?: Tone;
  dot?: boolean;
}) {
  return <span className={`badge tone-${tone}`}>
    {dot && <span className="status-dot" aria-hidden="true" />}
    {children}
  </span>;
}

type Theme = "system" | "light" | "dark";

export function ThemeControl() {
  const [theme, setTheme] = useState<Theme>(() => {
    const value = document.documentElement.dataset.themePreference;
    return value === "light" || value === "dark" ? value : "system";
  });

  useLayoutEffect(() => {
    const media = matchMedia("(prefers-color-scheme: dark)");
    const apply = () => {
      document.documentElement.dataset.themePreference = theme;
      document.documentElement.dataset.theme = theme === "system"
        ? (media.matches ? "dark" : "light")
        : theme;
    };
    apply();
    if (theme === "system") {
      media.addEventListener("change", apply);
      return () => media.removeEventListener("change", apply);
    }
  }, [theme]);

  const Icon = theme === "system" ? Monitor : theme === "light" ? Sun : Moon;
  return <label className="select-wrap theme-control">
    <Icon size={16} aria-hidden="true" />
    <select
      aria-label="Цветовая тема"
      value={theme}
      onChange={event => {
        const next = event.currentTarget.value as Theme;
        setTheme(next);
        try { localStorage.setItem("matterpod-theme", next); } catch {}
      }}
    >
      <option value="system">Системная</option>
      <option value="light">Светлая</option>
      <option value="dark">Тёмная</option>
    </select>
    <ChevronDown size={13} aria-hidden="true" />
  </label>;
}
