/**
 * Published offer suffix for a plan label (jacked/data/plan_prices.json).
 * No matching row, no suffix. The separator is a middle dot (U+00B7).
 * The text belongs INSIDE the plan label: a sibling span is dropped when
 * the card patch replaces the single [data-plan-label] element.
 */

function planOfferBits(acct) {
    const price = acct && acct.plan && acct.plan.list_price;
    if (!price || typeof price !== 'object') return null;
    const multiple = typeof price.usage_multiple === 'string' ? price.usage_multiple.trim() : '';
    const scope = typeof price.multiple_scope === 'string' ? price.multiple_scope.trim() : '';
    const display = typeof price.display === 'string' ? price.display.trim() : '';
    const multipleText = multiple ? (scope ? multiple + ' ' + scope : multiple) : '';
    if (!multipleText && !display) return null;
    return { multiple: multiple, multipleText: multipleText, display: display, price: price };
}

/** Visible suffix, including the leading middle dot, or ''. */
function planOfferSuffix(acct) {
    const bits = planOfferBits(acct);
    if (!bits) return '';
    const parts = [];
    if (bits.multipleText) parts.push(bits.multipleText);
    if (bits.display) parts.push(bits.display);
    return ' \u00b7 ' + parts.join(' \u00b7 ');
}

/** Hover lines: "10x Pro", the note, and the list-price caveat. */
function planOfferTitle(acct) {
    const bits = planOfferBits(acct);
    if (!bits) return [];
    const price = bits.price;
    const out = [];
    const compared = typeof price.compared_to === 'string' ? price.compared_to.trim() : '';
    if (bits.multiple && compared) out.push(bits.multiple + ' ' + compared);
    const note = typeof price.note === 'string' ? price.note.trim() : '';
    if (note) out.push(note);
    const when = typeof price.verified_at === 'string' ? price.verified_at.trim() : '';
    out.push('Published list price' + (when ? ', checked ' + when : '') + '. Not an invoice.');
    return out;
}
