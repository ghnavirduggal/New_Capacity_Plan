/**
 * A colleague's name as the API resolved it from their user id: the name they chose
 * in their profile, else the identity provider's name (never an e-mail for viewers).
 * When the chosen name differs from the identity provider's, a "renamed" marker is
 * shown; hovering or focusing it shows the identity provider's name.
 */
export default function PersonName({ name, renamed, idpName }: { name?: string | null; renamed?: boolean | null; idpName?: string | null }) {
  const label = String(name || "A colleague");
  if (!renamed || !idpName) return <>{label}</>;
  return (
    <span className="person-name">
      {label}
      <span className="person-renamed" tabIndex={0} data-tip={`Name from sign-in: ${idpName}`}>
        renamed<span className="visually-hidden">; name from sign-in: {idpName}</span>
      </span>
    </span>
  );
}
