import { redirect } from "next/navigation";

/** FTE Demand uploads now live in Settings › Data uploads. */
export default function DemandPage() {
  redirect("/settings?upload=fte_demand#settings-uploads");
}
