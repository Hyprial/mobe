/**
 * Decision record (first-use onboarding, #522 F03 / B03, 2026-12-12):
 * - Modal help dialog for preparing Pi on the local computer, built on the shared Dialog
 *   primitive so focus trapping, Escape handling and trigger focus restoration stay unified.
 * - Closing via Escape or 关闭 preserves the caller's selected harness and auth mode.
 *   Clicking 使用 Pi selects Pi without claiming Pi is installed or connected.
 * - Official links render as anchors only when validated https URLs are provided by a host;
 *   otherwise they display the official host/path and notify via useNotifyUnavailable on click.
 */
import { Button, Dialog } from '../../components/primitives';
import { useNotifyUnavailable } from '../../components/notifications';
import { safeAuthorizationUrl } from '../../features/account';
import {
  PI_GUIDE_STEPS,
  PI_OFFICIAL_LINKS,
  type FirstUseExternalLinks,
  type PiOfficialLink,
} from './first-use-model';

export interface PiGuideDialogProps {
  readonly open: boolean;
  readonly onClose: () => void;
  readonly onUsePi: () => void;
  readonly externalLinks?: FirstUseExternalLinks;
}

function linkUrlFor(link: PiOfficialLink, externalLinks?: FirstUseExternalLinks): string | undefined {
  const raw = externalLinks
    ? (link.id === 'home' ? externalLinks.piHome : externalLinks.piQuickstart)
    : document.head.querySelector<HTMLLinkElement>(`link[rel="help"]#pi-${link.id}`)?.href;
  return safeAuthorizationUrl(raw);
}

export function PiGuideDialog({ open, onClose, onUsePi, externalLinks }: PiGuideDialogProps) {
  const notifyUnavailable = useNotifyUnavailable();

  return (
    <Dialog
      open={open}
      title="准备 Pi"
      description="按以下步骤在本机准备 Pi，完成后再回到 mobe 选择使用。"
      closeLabel="关闭"
      onClose={onClose}
      actions={[
        { label: '关闭', variant: 'secondary', onClick: onClose },
        { label: '使用 Pi', variant: 'primary', onClick: onUsePi },
      ]}
    >
      <div className="first-use__guide">
        <ol className="first-use__guide-steps">
          {PI_GUIDE_STEPS.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>
        <div className="first-use__guide-links" role="group" aria-label="Pi 官方参考">
          {PI_OFFICIAL_LINKS.map((link) => {
            const href = linkUrlFor(link, externalLinks);
            return (
              <div key={link.id} className="first-use__guide-link-row">
                {href ? (
                  <a
                    className="first-use__guide-anchor"
                    href={href}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    {link.label}
                  </a>
                ) : (
                  <Button
                    variant="text"
                    size="compact"
                    onClick={() =>
                      notifyUnavailable(link.unavailableSubject, {
                        source: `first-use.pi-${link.id}`,
                        code: 'EXTERNAL_LINK_UNCONFIGURED',
                      })
                    }
                  >
                    {link.label}
                  </Button>
                )}
                <code className="first-use__guide-host">{link.hostLabel}</code>
              </div>
            );
          })}
        </div>
        <p className="first-use__guide-note">
          点击「使用 Pi」只会选中 Pi 作为配置方向，不会校验电脑是否已安装或已连接 Pi。
        </p>
      </div>
    </Dialog>
  );
}
