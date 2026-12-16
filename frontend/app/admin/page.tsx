import AppShell from "../_components/AppShell";
import AdminClient from "./admin-client";

export default function AdminPage() {
  return (
    <AppShell crumbs="CAP-CONNECT / Admin">
      <AdminClient />
    </AppShell>
  );
}
