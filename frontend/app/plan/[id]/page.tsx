import { notFound } from "next/navigation";
import PlanDetailClient from "../plan-detail-client";

type PageProps = {
  params: Promise<{ id: string }>;
};

export default async function PlanDetailPage({ params }: PageProps) {
  const { id } = await params;
  const planId = Number(id);
  if (!Number.isInteger(planId) || planId < 1) notFound();
  return <PlanDetailClient planId={planId} />;
}
