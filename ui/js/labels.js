/**
 * The company's own words for the things the platform names (WP1).
 *
 * One place for labels: a screen asks for the term, never for the English word, so a company that calls a location a
 * "Branch" sees its word everywhere and nothing else changes. The stored kind of a place is plant / office / store (a
 * semantic enum); it is shown through `Labels.kind`, never printed as it is stored.
 *
 * The words below are only what a screen shows before the company's own labels have loaded, and what it falls back to
 * if the API cannot be reached. This file and docs are the only places an organisation word is written by hand.
 */
const LABEL_WORDS = {
  legal_entity: ["Legal entity", "Legal entities"],
  org_unit: ["Organisation unit", "Organisation units"],
  location: ["Location", "Locations"],
  plant: ["Plant", "Plants"],
  office: ["Office", "Offices"],
  store: ["Store", "Stores"],
  department: ["Department", "Departments"],
  cost_centre: ["Cost centre", "Cost centres"],
  supplier: ["Supplier", "Suppliers"],
  item: ["Item", "Items"],
  request: ["Purchase request", "Purchase requests"],
  rfq: ["Request for quotation", "Requests for quotation"],
  purchase_order: ["Purchase order", "Purchase orders"],
  invoice: ["Invoice", "Invoices"],
  payment: ["Payment", "Payments"],
};

const Labels = {
  words: null,

  /** Fetch this company's labels once; every call after the first is free. Never throws. */
  async load() {
    if (this.words) return this.words;
    if (!this.pending) {
      this.pending = API.getJSON("/api/labels")
        .then((payload) => {
          this.words = (payload && payload.labels) || {};
          return this.words;
        })
        .catch(() => {
          this.words = {};
          return this.words;
        });
    }
    return this.pending;
  },

  /** The company's word for a term: singular, or plural when the count is anything but one. */
  term(term, count) {
    const mine = this.words && this.words[term];
    const words = mine ? [mine.singular, mine.plural] : LABEL_WORDS[term];
    if (!words) return String(term || "");
    return count === undefined || Number(count) === 1 ? words[0] : words[1];
  },

  /** The company's word for a place's kind (plant, office, store); an untyped place reads as a place. */
  kind(value) {
    const key = String(value || "location");
    return this.term(LABEL_WORDS[key] ? key : "location");
  },
};
