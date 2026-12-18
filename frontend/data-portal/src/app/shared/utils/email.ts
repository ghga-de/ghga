/**
 * Showing email addresses that are written to fool address harvesters
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

/**
 * Turn an email address written like "dac[at]example[dot]org" into a usable one.
 * Only pages behind a login should use this, since public ones keep the address obscured.
 * @param address - the address as written in the metadata
 * @returns the address with @ and dots, which is unchanged if it was not obscured
 */
export function plainEmail(address: string): string {
  return address
    .replace(/\s*[[(]\s*at\s*[\])]\s*/gi, '@')
    .replace(/\s*[[(]\s*dot\s*[\])]\s*/gi, '.');
}
