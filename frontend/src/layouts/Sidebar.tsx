import { useCallback, useRef, useState, type KeyboardEvent } from 'react';
import { NavLink } from 'react-router-dom';
import { useBackendHealth } from '../hooks/useBackendHealth';

/** Primary sidebar destinations (audit §2.2). Routes stay unchanged. */
const NAV_ITEMS = [
  { to: '/', label: 'Библиотека', icon: '▤', end: true },
  { to: '/search', label: 'Поиск статей', icon: '⌕', end: false },
  { to: '/settings', label: 'Настройки', icon: '⚙', end: false },
] as const;

const COLLAPSE_STORAGE_KEY = 'researchos.sidebar.collapsed';

function readCollapsed(): boolean {
  try {
    return window.localStorage.getItem(COLLAPSE_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

/**
 * Desktop sidebar shell (audit §2): persistent navigation, collapse toggle
 * and the backend availability indicator. Keyboard: Tab reaches every link;
 * ArrowUp/ArrowDown/Home/End move focus between items.
 */
export function Sidebar() {
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const navRef = useRef<HTMLElement>(null);

  const toggleCollapsed = () => {
    setCollapsed((current) => {
      const next = !current;
      try {
        window.localStorage.setItem(COLLAPSE_STORAGE_KEY, String(next));
      } catch {
        // Persistence failure only affects the next session.
      }
      return next;
    });
  };

  /** Roving focus between nav links with the arrow keys. */
  const handleNavKeyDown = useCallback((event: KeyboardEvent<HTMLElement>) => {
    const links = navRef.current?.querySelectorAll<HTMLAnchorElement>('.sidebar__link');
    if (!links || links.length === 0) return;
    const currentIndex = Array.from(links).findIndex((link) => link === document.activeElement);
    let nextIndex: number | null = null;
    if (event.key === 'ArrowDown') nextIndex = (currentIndex + 1) % links.length;
    else if (event.key === 'ArrowUp')
      nextIndex = currentIndex <= 0 ? links.length - 1 : currentIndex - 1;
    else if (event.key === 'Home') nextIndex = 0;
    else if (event.key === 'End') nextIndex = links.length - 1;
    if (nextIndex !== null) {
      event.preventDefault();
      links[nextIndex].focus();
    }
  }, []);

  return (
    <aside className={`app-sidebar${collapsed ? ' app-sidebar--collapsed' : ''}`}>
      <NavLink
        to="/"
        end
        className="sidebar__brand"
        aria-label={collapsed ? 'ResearchOS — библиотека' : undefined}
      >
        <span className="sidebar__brand-mark" aria-hidden="true">
          R
        </span>
        <span className="sidebar__brand-name">ResearchOS</span>
      </NavLink>

      <nav
        className="sidebar__nav"
        aria-label="Основная навигация"
        ref={navRef}
        onKeyDown={handleNavKeyDown}
      >
        {NAV_ITEMS.map((item) => (
          <NavLink
            key={item.to}
            to={item.to}
            end={item.end}
            className={({ isActive }) =>
              `sidebar__link${isActive ? ' sidebar__link--active' : ''}`
            }
            title={collapsed ? item.label : undefined}
          >
            <span className="sidebar__link-icon" aria-hidden="true">
              {item.icon}
            </span>
            <span className="sidebar__link-label">{item.label}</span>
          </NavLink>
        ))}
      </nav>

      <button
        type="button"
        className="sidebar__toggle"
        onClick={toggleCollapsed}
        aria-expanded={!collapsed}
        aria-label={collapsed ? 'Развернуть меню' : 'Свернуть меню'}
        title={collapsed ? 'Развернуть меню' : 'Свернуть меню'}
      >
        <span aria-hidden="true">{collapsed ? '»' : '«'}</span>
        <span className="sidebar__toggle-label">
          {collapsed ? 'Развернуть' : 'Свернуть'}
        </span>
      </button>

      <BackendStatus collapsed={collapsed} />
    </aside>
  );
}

const BACKEND_LABELS: Readonly<Record<ReturnType<typeof useBackendHealth>['state'], string>> = {
  checking: 'Backend: проверка…',
  ready: 'Backend: готов',
  unavailable: 'Backend: недоступен',
};

/**
 * Backend availability indicator (audit §6.7): reflects only real probe
 * results of `GET /health`; a failed probe offers an explicit retry.
 */
function BackendStatus({ collapsed }: { collapsed: boolean }) {
  const { state, retry } = useBackendHealth();
  return (
    <div
      className={`backend-status backend-status--${state}`}
      role="status"
      title={BACKEND_LABELS[state]}
    >
      <span className="backend-status__dot" aria-hidden="true" />
      <span className="backend-status__label">{BACKEND_LABELS[state]}</span>
      {state === 'unavailable' && !collapsed ? (
        <button type="button" className="btn btn--ghost btn--small" onClick={retry}>
          Повторить
        </button>
      ) : null}
    </div>
  );
}