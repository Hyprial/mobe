/**
 * Test-environment wiring only. The fixture chat mock port that used to be
 * registered here is deleted with the old chat pages (GUI rework P1 layer G,
 * 2026-12-09): chat is tested through capabilities and the one chat view.
 */
import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';

afterEach(() => {
  cleanup();
});
