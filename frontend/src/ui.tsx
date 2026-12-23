import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { ChevronDown, Ellipsis, Monitor, Moon, Sun, X } from "lucide-react";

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

export function CardStatus({ label, tone, details }: {
  label: string;
  tone: Tone;
  details?: ReactNode;
}) {
  const tooltipId = useId();
  return <span className={`card-status tone-${tone}`}>
    <span className="card-status-indicator" role="img" aria-label={label}
      tabIndex={0} aria-describedby={details ? tooltipId : undefined}>
      <span className="status-dot" aria-hidden="true" />
    </span>
    <span className="card-status-tooltip" id={tooltipId} role="tooltip">
      {label}
      {details}
    </span>
  </span>;
}

export type CardAction = "edit" | "delete";

export function CardActions({ label, onSelect, canDelete = true, showDelete = true }: {
  label: string;
  onSelect: (action: CardAction) => void;
  canDelete?: boolean;
  showDelete?: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const menuId = useId();
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    if (expanded) menu.current?.querySelector("button")?.focus();
  }, [expanded]);

  useEffect(() => {
    if (!expanded) return;
    function dismiss(event: PointerEvent) {
      if (event.target instanceof Node && !root.current?.contains(event.target)) setExpanded(false);
    }
    document.addEventListener("pointerdown", dismiss);
    return () => document.removeEventListener("pointerdown", dismiss);
  }, [expanded]);

  function close() {
    setExpanded(false);
    trigger.current?.focus();
  }

  function select(action: CardAction) {
    if (action === "delete" && (!canDelete || !showDelete)) return;
    close();
    onSelect(action);
  }

  function navigate(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape") {
      event.preventDefault();
      close();
      return;
    }
    const items = Array.from(event.currentTarget.querySelectorAll("button"));
    const current = items.findIndex(item => item === document.activeElement);
    let next: number;
    switch (event.key) {
      case "ArrowDown": next = (current + 1) % items.length; break;
      case "ArrowUp": next = (current + items.length - 1) % items.length; break;
      case "Home": next = 0; break;
      case "End": next = items.length - 1; break;
      default: return;
    }
    event.preventDefault();
    items[next]?.focus();
  }

  return <div className="card-actions" ref={root} onBlur={event => {
    if (!event.currentTarget.contains(event.relatedTarget)) setExpanded(false);
  }}>
    <button ref={trigger} className="icon-button more" type="button" aria-label={label}
      aria-haspopup="menu" aria-expanded={expanded} aria-controls={expanded ? menuId : undefined}
      onClick={() => setExpanded(!expanded)}>
      <Ellipsis size={20} aria-hidden="true" />
    </button>
    {expanded && <div ref={menu} id={menuId} className="card-menu" role="menu" aria-label={label}
      onKeyDown={navigate}>
      <button className="button" type="button" role="menuitem" tabIndex={-1} onClick={() => select("edit")}>Изменить</button>
      {showDelete && <button className="button danger-text" type="button" role="menuitem" tabIndex={-1}
        aria-disabled={!canDelete || undefined} onClick={() => select("delete")}>Удалить</button>}
    </div>}
  </div>;
}

export function Modal({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useLayoutEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    const trigger = document.activeElement;
    const previous = document.body.style.overflow;
    dialog.showModal();
    document.body.style.overflow = "hidden";
    return () => {
      dialog.close();
      document.body.style.overflow = previous;
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus();
    };
  }, []);
  return (
    <dialog
      ref={ref}
      className="modal"
      aria-labelledby={titleId}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal-inner">
        <header className="modal-header">
          <h2 id={titleId}>{title}</h2>
          <button
            className="icon-button"
            onClick={onClose}
            aria-label="Закрыть"
          >
            <X size={21} />
          </button>
        </header>
        {children}
      </div>
    </dialog>
  );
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
