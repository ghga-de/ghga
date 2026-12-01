/**
 * Checking ORCIDs
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

const ORCID_PATTERN = /^\d{15}[\dX]$/;

/**
 * The result of checking an ORCID: the normalized ORCID, or why it is invalid
 */
export type OrcidCheck =
  | { orcid: string; error?: undefined }
  | { orcid?: undefined; error: 'format' | 'checksum' };

/**
 * Compute the check digit of the first 15 digits of an ORCID (ISO 7064 11,2).
 * @param digits - the 15 digits before the check digit
 * @returns the check digit, which is a digit or X
 */
function orcidCheckDigit(digits: string): string {
  let total = 0;
  for (const digit of digits) total = (total + Number(digit)) * 2;
  const remainder = (12 - (total % 11)) % 11;
  return remainder === 10 ? 'X' : String(remainder);
}

/**
 * Check an ORCID as typed or pasted, with or without the orcid.org prefix,
 * and with hyphens, spaces or nothing between the groups of digits.
 * @param value - the ORCID as entered
 * @returns the ORCID in its canonical form like 0000-0002-1825-0097, or the kind of error
 */
export function checkOrcid(value: string): OrcidCheck {
  const digits = value
    .trim()
    .replace(/^(https?:\/\/)?(www\.)?orcid\.org\//i, '')
    .replace(/[\s-]/g, '')
    .toUpperCase();
  if (!ORCID_PATTERN.test(digits)) return { error: 'format' };
  if (orcidCheckDigit(digits.slice(0, 15)) !== digits[15]) return { error: 'checksum' };
  return { orcid: digits.replace(/(.{4})(?!$)/g, '$1-') };
}
