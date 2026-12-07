import { useMediaQuery } from '@mantine/hooks';

/**
 * True on phone-sized screens. Same breakpoint as the header tabs, which
 * are hidden below it (Mantine "sm" = 48em), so the bottom bar and the
 * hidden tabs always switch together.
 */
export function useIsPhone(): boolean {
  return useMediaQuery('(max-width: 47.99em)') ?? false;
}
