import { NavLink, Outlet } from 'react-router-dom';

/** Application shell: brand header, primary navigation, routed content. */
export function AppLayout() {
  return (
    <div className="app-shell">
      <header className="app-header">
        <div className="app-header__inner">
          <NavLink to="/" className="brand" aria-label="ResearchOS — библиотека">
            <span className="brand__mark" aria-hidden="true">
              R
            </span>
            <span className="brand__name">ResearchOS</span>
          </NavLink>
          <nav className="main-nav" aria-label="Основная навигация">
            <NavLink
              to="/"
              end
              className={({ isActive }) => (isActive ? 'main-nav__link main-nav__link--active' : 'main-nav__link')}
            >
              Библиотека
            </NavLink>
            <NavLink
              to="/search"
              className={({ isActive }) => (isActive ? 'main-nav__link main-nav__link--active' : 'main-nav__link')}
            >
              Поиск статей
            </NavLink>
          </nav>
        </div>
      </header>
      <main className="app-main">
        <Outlet />
      </main>
      <footer className="app-footer">
        <span>ResearchOS — исследовательская рабочая среда</span>
      </footer>
    </div>
  );
}