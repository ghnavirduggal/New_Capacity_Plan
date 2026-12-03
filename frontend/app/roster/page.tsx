import { redirect } from "next/navigation";

/** The shift schedule upload now lives in Settings › Data uploads. */
export default function RosterPage() {
  redirect("/settings?upload=shift#settings-uploads");
}
