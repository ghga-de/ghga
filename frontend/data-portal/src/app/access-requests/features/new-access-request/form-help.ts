/**
 * Help texts and examples for the fields of the access request form
 * @copyright The GHGA Authors
 * @license Apache-2.0
 */

/**
 * The help text of each field, shown behind the "?" next to it.
 * Lines starting with "- " become a list.
 * @param maxAccess - the longest access that can be requested, such as "2 years"
 * @returns the help texts by field name
 */
export function fieldHelp(maxAccess: string) {
  // Closes the help of every published field, so the three texts cannot drift apart.
  const published = `If access is granted, GHGA publishes the project title, your institution and the lay summary, in reports or on its website. Your name and the rest of the request are not published.`;
  return {
    name: [
      `Taken from your GHGA account, so you can't change it here.`,
      `Access is granted to this account only. If this isn't the account that should get access, stop here and sign in with the right one.`,
    ],
    email: [
      `GHGA and the DAC use this address to contact you about this request. It's your LS Login email at first, but you can give another address here.`,
      `We send a code to any other address, to check that it's yours. Addresses you have verified are offered when you click into the field, until their verification expires. You can remove them on your account page.`,
      `Access is granted to your GHGA account, whichever address you give here.`,
    ],
    institution: [
      `The organisation you work for and carry out the project at, usually a university, university hospital or research institute. Your department goes in the next field.`,
      `Start typing and pick your institution from the list. The suggestions come from the Research Organization Registry (ROR), a public directory of research organisations. Picking from the list links your request to the ROR record and fills in city and country.`,
      `If your institution isn't listed, choose to use the name as typed. The DAC then checks the name by hand.`,
      published,
    ],
    department: [
      `Your department, institute, clinic or research group within the institution, for example "Institute of Human Genetics".`,
      `In a large institution, this tells the DAC where the work happens.`,
    ],
    street: [
      `Street and building number of your institution's official address, not your home address.`,
      `ROR doesn't store street addresses, so this field isn't filled in for you.`,
    ],
    postcode: [`Postcode of your institution's address.`],
    city: [
      `City of your institution's address. It's filled in when you pick your institution from the list, and you can correct it.`,
    ],
    country: [
      `Country of your institution's address. It's filled in when you pick your institution from the list.`,
      `The country matters because data protection rules differ between countries, for example inside and outside the EU.`,
    ],
    isResponsible: [
      `The responsible investigator is legally accountable for the project and for how the data is used. This is usually a group leader, principal investigator or professor.`,
      `Choose Yes if that's you. If you're a PhD student, postdoc or staff member working on someone else's project, choose No and give their details.`,
    ],
    riName: [
      `Full name of the person legally accountable for the project, with their academic title if they use one.`,
      `The DAC may contact them to confirm that they support this request.`,
    ],
    riEmail: [`Their institutional email address, not a private one.`],
    orcid: [
      `An ORCID is a free, permanent identifier for researchers, with 16 characters like 0000-0002-1825-0097. It helps the DAC find your publications and tell you apart from people with similar names.`,
      `The form checks the last character, which catches most typos. If you don't have an ORCID, you can register at orcid.org or leave this empty.`,
    ],
    title: [
      `A short, descriptive title for the project, up to 150 characters. Leave out confidential details.`,
      published,
    ],
    aims: [
      `What the project wants to find out, as concrete research questions or hypotheses. Numbered aims work well.`,
      `The DAC checks your aims against the conditions under which the data was collected. Vague aims such as "study genetic variation" make that hard and often lead to follow-up questions.`,
    ],
    analysis: [
      `How you'll work with the data. Include:`,
      `- the methods and tools you'll use`,
      `- whether you'll link the data with other data`,
      `- a rough timeline`,
      `- how you'll share results, for example publications or talks, and whether only aggregate results leave your environment`,
    ],
    keywords: [
      `Up to five terms that describe the project, separated by commas, for example a disease, a method or a data type.`,
    ],
    laySummary: [
      `A short description that someone without a scientific background can follow: what you want to find out, why it matters, and how this data helps.`,
      `Avoid jargon and abbreviations. Three to six sentences are usually enough.`,
      published,
    ],
    purpose: [
      `The main reason you need the data. Pick the option that fits best:`,
      `- Research on a specific disease: the project is about one disease or group of diseases.`,
      `- Health, medical or biomedical research: broader health research, not limited to one disease.`,
      `- Population or ancestry research: population history or genetic ancestry.`,
      `- Methods or tool development: building or testing methods, software or pipelines.`,
      `- Other: none of these fits. Describe the purpose in the details below.`,
      `The DAC checks this against the conditions under which the data was collected.`,
    ],
    purposeDetails: [
      `What the purpose is, if you chose Other, in a sentence or two.`,
      `For any other purpose you can add what the choice leaves out, for example a second purpose of the project.`,
    ],
    disease: [
      `The disease or group of diseases the project is about.`,
      `If you can, add an ontology code such as MONDO, ORPHA or ICD-10, for example "breast cancer (MONDO:0007254)". A code makes it easier for the DAC to match your project to the consent.`,
    ],
    commercial: [
      `Answer Yes if a company is involved in any way: the project is for-profit, a company funds it or takes part in it, or the results will feed into a commercial product or service.`,
      `Some data may only be used for non-commercial research, so the DAC needs to know. If you're unsure, answer Yes and explain in the note at the end of the form.`,
    ],
    ethicsStatus: [
      `Whether an ethics committee (also called an institutional review board, IRB) has approved this project.`,
      `- Approved: you have the approval and can give its details.`,
      `- Applied for: you've applied but have no decision yet. The DAC may wait for the approval before granting access.`,
      `- Not required: the rules where you work don't require approval for this project. You'll be asked why.`,
    ],
    ethicsCommittee: [
      `Name of the committee that approved the project, for example the ethics committee of your university or medical faculty.`,
    ],
    ethicsDate: [`The date on the approval letter.`],
    ethicsReference: [
      `The reference or file number on the approval letter. The DAC may ask you for a copy of the letter.`,
    ],
    ethicsReason: [
      `Explain briefly why this project needs no ethics approval where you work. If you can, refer to the rule or to a written statement from your ethics committee.`,
    ],
    location: [
      `Where the data will be once you've downloaded and decrypted it.`,
      `- Institutional HPC or server: a cluster or server run by your institution's IT.`,
      `- Workstation: a single computer, such as a desktop in your office.`,
      `- Cloud: a commercial or academic cloud service. You'll be asked for the provider and region.`,
      `The DAC uses this to judge whether the data will be protected well enough.`,
    ],
    cloudProvider: [
      `The company or organisation that runs the cloud service, for example a commercial provider or the de.NBI Cloud.`,
    ],
    cloudRegion: [
      `The data centre region where the data will be stored, as the provider names it, for example eu-central-1 (Frankfurt).`,
      `The region tells the DAC which country's laws apply to the data.`,
    ],
    environment: [
      `Describe the system where the data will be stored and analysed:`,
      `- who runs it and where it is`,
      `- how access is controlled, for example named accounts and two-factor authentication`,
      `- how the data is protected, for example Crypt4GH encryption at rest, or certifications such as ISO 27001`,
      `A few sentences are enough. Your IT department can help.`,
    ],
    securityConfirmed: [
      `By ticking this, you confirm that the data is encrypted whenever it's stored, is only processed on systems covered by your institution's IT security policy, and can't be accessed by anyone but you.`,
      `If you can't confirm all of this, leave the box unticked and describe your setup in the field above. Your IT department can help.`,
    ],
    protectionConcept: [
      `A data protection concept describes how personal data is handled: which data, for what purpose, who has access, and which technical and organisational measures protect it.`,
      `Many institutions have one for research computing. Your data protection officer can tell you whether it covers this project.`,
    ],
    dpoName: [
      `The data protection officer at your institution. You'll usually find them on your institution's website under data protection (Datenschutz).`,
      `The DAC may contact them about how the data will be handled.`,
    ],
    dpoEmail: [
      `The official address of the data protection officer or office. Many institutions use a shared mailbox for this.`,
    ],
    itName: [
      `The person or team responsible for IT security at your institution, or for the system you'll use.`,
      `Optional, but it helps if the DAC has technical questions.`,
    ],
    itEmail: [`Their email address, or the address of your IT security team.`],
    accessStarts: [
      `The date from which you need access, usually today or the planned start of your analysis.`,
    ],
    accessEnds: [
      `The date until which you need access. Access ends on this date and can last at most ${maxAccess}.`,
      `If the project takes longer, send a new request before access ends.`,
    ],
    noteToDac: [
      `Anything that helps the DAC understand this request and doesn't fit elsewhere. For example:`,
      `- an earlier request was declined because you used the wrong account, and this request comes from the right one`,
      `- you're also requesting a related dataset`,
      `- a company is involved and you want to explain how`,
      `Leave it empty if there's nothing to add.`,
    ],
  } as const;
}

/**
 * The hint below each field whose answer GHGA publishes
 */
export const PUBLISHED_HINT = 'Published by GHGA if access is granted.';

/**
 * Examples of answers to the free text questions, from a fictitious request
 */
export const EXAMPLES = {
  aims: `(1) Test whether rare germline variants in DNA-repair and drug-metabolism genes are associated with pathological complete response (pCR) to neoadjuvant chemotherapy. (2) Build and validate a polygenic score for pCR. (3) Test whether candidate variants act through tumour expression of drug-response pathways.`,
  analysis: `Gene-based rare-variant burden tests (SKAT-O), polygenic score with cross-validation, eQTL-style analysis of candidate variants against tumour expression (needs GHGAD00000000005). No linkage with other external data. Timeline: months 1–6 analysis, 7–12 replication and manuscript. Results are shared with the study PI for interpretation before submission and published in aggregate only.`,
  laySummary: `Chemotherapy before surgery shrinks the tumour completely in some women with early breast cancer, but not in others. We want to find out whether inherited differences in the genome help explain this. Knowing this could help doctors choose the right treatment earlier and spare patients treatments that are unlikely to work.`,
} as const;
