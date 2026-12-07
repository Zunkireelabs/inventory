import { t } from '@lingui/core/macro';
import {
  Box,
  Divider,
  Drawer,
  Portal,
  Group,
  Stack,
  Text,
  UnstyledButton,
  useMantineColorScheme
} from '@mantine/core';
import {
  IconBell,
  IconDots,
  IconLogout,
  IconMoonStars,
  IconQrcode,
  IconSun,
  IconUser
} from '@tabler/icons-react';
import { Suspense, lazy, type ReactNode, useState } from 'react';
import { useMatch, useNavigate } from 'react-router-dom';

import { getNavTabs } from '../../defaults/links';
import { doLogout } from '../../functions/auth';
import { useGlobalSettingsState } from '../../states/SettingsStates';
import { useUserState } from '../../states/UserState';

const BarcodeScanDialog = lazy(() => import('../barcodes/BarcodeScanDialog'));

// Tabs shown in the bar, in this order. Everything else visible goes under More.
const BAR_TABS = ['home', 'sales', 'part', 'stock'];
// Tabs listed under More (when the central tab rules leave them visible).
const MORE_TABS = ['purchasing', 'reports'];

export const MOBILE_BAR_HEIGHT = 60;

function BarItem({
  icon,
  label,
  active,
  onClick
}: Readonly<{
  icon: ReactNode;
  label: string;
  active?: boolean;
  onClick: () => void;
}>) {
  return (
    <UnstyledButton
      onClick={onClick}
      aria-label={label}
      aria-current={active ? 'page' : undefined}
      style={{
        flex: 1,
        height: MOBILE_BAR_HEIGHT,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 2,
        color: active ? 'var(--mantine-primary-color-filled)' : 'inherit',
        opacity: active ? 1 : 0.75
      }}
    >
      {icon}
      <Text size='xs' fw={active ? 700 : 500} lh={1.1}>
        {label}
      </Text>
    </UnstyledButton>
  );
}

function MoreRow({
  icon,
  label,
  onClick
}: Readonly<{ icon: ReactNode; label: string; onClick: () => void }>) {
  return (
    <UnstyledButton onClick={onClick} py='sm' px='xs' style={{ width: '100%' }}>
      <Group gap='md'>
        {icon}
        <Text>{label}</Text>
      </Group>
    </UnstyledButton>
  );
}

/**
 * Bottom navigation for phones: Home, Sales, Products, Stock, More.
 * Which tabs exist comes from getNavTabs (the central tab rules), so a
 * hidden or permission-less tab never appears here.
 */
export function MobileBottomBar({
  openNotifications
}: Readonly<{ openNotifications: () => void }>) {
  const user = useUserState();
  const navigate = useNavigate();
  const match = useMatch(':tabName/*');
  const current = match?.params.tabName ?? 'home';
  const globalSettings = useGlobalSettingsState();
  const { colorScheme, toggleColorScheme } = useMantineColorScheme();
  const [moreOpen, setMoreOpen] = useState(false);
  const [scanOpen, setScanOpen] = useState(false);

  const tabs = getNavTabs(user);
  const barTabs = BAR_TABS.map((name) =>
    tabs.find((tab) => tab.name === name)
  ).filter((tab) => !!tab);
  const moreTabs = MORE_TABS.map((name) =>
    tabs.find((tab) => tab.name === name)
  ).filter((tab) => !!tab);

  const label = (name: string, title: string) =>
    name === 'home' ? t`Home` : title;
  const moreActive = moreTabs.some((tab) => tab.name === current);

  const go = (path: string) => {
    setMoreOpen(false);
    navigate(path);
  };

  return (
    <>
      <Portal>
      <Box
        component='nav'
        aria-label={t`Main navigation`}
        style={{
          position: 'fixed',
          left: 0,
          right: 0,
          bottom: 0,
          zIndex: 150,
          display: 'flex',
          paddingBottom: 'env(safe-area-inset-bottom)',
          background: 'var(--mantine-color-body)',
          borderTop: '1px solid var(--mantine-color-default-border)'
        }}
      >
        {barTabs.map((tab) => (
          <BarItem
            key={tab.name}
            icon={tab.icon}
            label={label(tab.name, tab.title)}
            active={current === tab.name}
            onClick={() => go(`/${tab.name}`)}
          />
        ))}
        <BarItem
          icon={<IconDots />}
          label={t`More`}
          active={moreActive || moreOpen}
          onClick={() => setMoreOpen(true)}
        />
      </Box>
      </Portal>

      <Drawer
        opened={moreOpen}
        onClose={() => setMoreOpen(false)}
        position='bottom'
        size='auto'
        title={t`More`}
        zIndex={250}
        styles={{
          content: { paddingBottom: 'env(safe-area-inset-bottom)' }
        }}
      >
        <Stack gap={0}>
          {moreTabs.map((tab) => (
            <MoreRow
              key={tab.name}
              icon={tab.icon}
              label={tab.title}
              onClick={() => go(`/${tab.name}`)}
            />
          ))}
          <MoreRow
            icon={<IconBell />}
            label={t`Notifications`}
            onClick={() => {
              setMoreOpen(false);
              openNotifications();
            }}
          />
          {globalSettings.isSet('BARCODE_ENABLE') && (
            <MoreRow
              icon={<IconQrcode />}
              label={t`Scan Barcode`}
              onClick={() => {
                setMoreOpen(false);
                setScanOpen(true);
              }}
            />
          )}
          <Divider my='xs' label={t`Account`} labelPosition='left' />
          <MoreRow
            icon={<IconUser />}
            label={t`Account settings`}
            onClick={() => go('/settings/user')}
          />
          <MoreRow
            icon={colorScheme === 'dark' ? <IconSun /> : <IconMoonStars />}
            label={t`Change Color Mode`}
            onClick={toggleColorScheme}
          />
          <MoreRow
            icon={<IconLogout />}
            label={t`Logout`}
            onClick={() => {
              setMoreOpen(false);
              doLogout(navigate);
            }}
          />
        </Stack>
      </Drawer>

      {scanOpen && (
        <Suspense fallback={null}>
          <BarcodeScanDialog opened={scanOpen} onClose={() => setScanOpen(false)} />
        </Suspense>
      )}
    </>
  );
}
