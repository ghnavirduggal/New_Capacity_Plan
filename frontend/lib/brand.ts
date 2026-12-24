/** The organisation this copy of the app is built for (spec 0007). Build-time settings:
 * NEXT_PUBLIC_ORG_NAME is the name in the menu and on new plans; NEXT_PUBLIC_ORG_LOGO is the
 * picture shown instead of the name, a file under public/ such as /assets/acme.svg. */
export type Brand = { name: string; logo: string; icon: string; initials: string };

export function brandOf(orgName?: string, orgLogo?: string): Brand {
  const name = orgName?.trim() || "Barclays";
  const logo = orgLogo?.trim() || "";
  // The shipped pictures are Barclays' own: never shown under another organisation's name.
  const barclays = /^barclays\b/i.test(name);
  return {
    name,
    logo: logo || (barclays ? "/assets/logo2.png" : ""),
    icon: barclays ? "/assets/icon.png" : logo,
    // For the collapsed menu, when there is no logo: the first letters of the first two words.
    initials: name.split(/\s+/).slice(0, 2).map((w) => [...w][0].toUpperCase()).join("")
  };
}

export const BRAND = brandOf(process.env.NEXT_PUBLIC_ORG_NAME, process.env.NEXT_PUBLIC_ORG_LOGO);
