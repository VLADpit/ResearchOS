import { useState } from 'react';
import { Button } from '../components/Button';
import { Card } from '../components/Card';
import { TranslationProvidersSettings } from '../features/translation/TranslationProvidersSettings';
import { useBackendHealth } from '../hooks/useBackendHealth';
import { getThemeMode, setThemeMode, type ThemeMode } from '../lib/theme';

const THEME_OPTIONS: ReadonlyArray<{ value: ThemeMode; label: string }> = [
  { value: 'system', label: 'Системная' },
  { value: 'light', label: 'Светлая' },
  { value: 'dark', label: 'Тёмная' },
];

const HEALTH_LABELS: Readonly<Record<ReturnType<typeof useBackendHealth>['state'], string>> = {
  checking: 'Проверка подключения…',
  ready: 'Backend готов',
  unavailable: 'Backend недоступен',
};

/**
 * Settings page (audit §6.5, stage 2): appearance theme and application
 * info. Theme persists to localStorage; the version comes from the build,
 * the backend state from the real health probe — nothing is simulated.
 */
export function SettingsPage() {
  const [themeMode, setThemeModeState] = useState<ThemeMode>(getThemeMode);
  const health = useBackendHealth();

  const changeTheme = (mode: ThemeMode) => {
    setThemeModeState(setThemeMode(mode));
  };

  return (
    <div className="page">
      <header className="page__header">
        <div>
          <h1 className="page__title">Настройки</h1>
          <p className="page__subtitle">
            Внешний вид, провайдеры перевода и сведения о приложении. Внешний вид хранится
            локально на этом компьютере.
          </p>
        </div>
      </header>

      <Card title="Внешний вид">
        <div className="settings-row">
          <label className="settings-row__label" htmlFor="settings-theme">
            Тема интерфейса
          </label>
          <select
            id="settings-theme"
            className="input input--select"
            value={themeMode}
            onChange={(event) => changeTheme(event.target.value as ThemeMode)}
          >
            {THEME_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>
      </Card>

      <TranslationProvidersSettings />

      <Card title="О приложении">
        <div className="settings-row">
          <span className="settings-row__label">Версия интерфейса</span>
          <span className="settings-row__value">{__APP_VERSION__}</span>
        </div>
        <div className="settings-row">
          <span className="settings-row__label">Backend</span>
          <span className="settings-row__value">{HEALTH_LABELS[health.state]}</span>
          {health.state === 'unavailable' ? (
            <Button variant="secondary" size="sm" onClick={health.retry}>
              Повторить
            </Button>
          ) : null}
        </div>
      </Card>
    </div>
  );
}