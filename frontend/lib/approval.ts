/** A plan's approval state as people read it, and its badge tone: one table for the Workspace
 * cards and the optimiser (RC11-13b: the optimiser showed the raw "draft"). */
export const APPROVAL_LABEL: Record<string, [string, string]> = {
  submitted: ["Pending approval", "amber"],
  approved: ["Approved", "green"],
  rejected: ["Changes requested", "red"],
  draft: ["Not submitted", ""],
};

export function approvalLabel(status: string | null | undefined): string {
  return (APPROVAL_LABEL[status || "draft"] ?? [String(status)])[0];
}
