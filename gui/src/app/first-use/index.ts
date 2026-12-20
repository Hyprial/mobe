/**
 * Decision record (first-use onboarding, #522 F01-F04 B01-B03, 2026-12-12):
 * - Barrel entry for the app-level first-use welcome and setup components.
 */
export { FirstUseWelcome, type FirstUseWelcomeProps } from './FirstUseWelcome';
export { FirstUseSetupCard, type FirstUseSetupCardProps } from './FirstUseSetupCard';
export { PiGuideDialog, type PiGuideDialogProps } from './PiGuideDialog';
export {
  PI_GUIDE_STEPS,
  PI_OFFICIAL_LINKS,
  SIGNED_OUT_STEPS,
  deriveFirstUseProgress,
  type FirstUseExternalLinks,
  type FirstUseProgress,
  type FirstUseStepId,
  type PiOfficialLink,
  type PiOfficialLinkId,
} from './first-use-model';
