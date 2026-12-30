import { OrganizationsManager } from '@/components/organizations-manager';
import type { Metadata } from 'next';

export const metadata: Metadata = {
  title: 'Organizations',
  description:
    'Create and manage organization workspaces, member permissions, and pending invitations.',
};

export default function OrgsPage() {
  return <OrganizationsManager />;
}
