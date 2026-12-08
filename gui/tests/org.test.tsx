import { render, screen } from '@testing-library/react';
import { FixtureApp } from '../src/dev/FixtureApp';

describe('shared organization workspace through product routes', () => {
  it('has no organization entry and no workspace when the preview has no org model', () => {
    render(<FixtureApp dataMode="fixture" />);
    expect(screen.queryByRole('button', { name: '组织' })).toBeNull();
    expect(document.querySelector('.org-workspace')).toBeNull();
  });
});
