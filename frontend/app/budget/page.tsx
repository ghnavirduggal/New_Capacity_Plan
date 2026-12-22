import { redirect } from "next/navigation";

/** Budgets are uploaded in Settings › Data uploads (one route, with the data-quality check). */
export default function BudgetPage() {
  redirect("/settings?upload=budget#settings-uploads");
}
