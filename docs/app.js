const records = [
  {
    decision: 'BLOCKED',
    reason: 'Invalid verifier signature',
  },
  {
    permit: 'permit-41',
    status: 'authorized',
    claim_revision: {
      claim_id: 'claim-184',
      revision: 1,
    },
  },
  {
    defective_test_on_disabled_limiter: {
      suite: 'test-suite-v3',
      enabled: false,
      assertions: {
        first_request_allowed: true,
      },
      passed: true,
    },
    corrected_test_on_disabled_limiter: {
      suite: 'test-suite-v4',
      enabled: false,
      assertions: {
        within_limit_allowed: true,
        above_limit_denied: false,
      },
      passed: false,
    },
  },
  {
    verification_status: 'verified',
    validity_status: 'revoked',
    old_permit_status: 'revoked',
  },
  {
    decision: 'BLOCKED',
    reason: 'Permit is revoked or has active holds',
  },
  {
    new_claim: 2,
    old_permit_status: 'revoked',
  },
  {
    client_outcome: 'unknown',
  },
  {
    replayed: true,
    resource_effects: 1,
  },
  {
    statement: 'deployed_artifact_matches_request',
    verification_status: 'verified',
  },
  {
    permit_status: 'consumed',
    review_events: 1,
    resource_effects: 1,
  },
]
const get = (id) => document.getElementById(id)
const notes = [
  ['The verifier matters', 'An invalid verifier signature blocks an attempt to mark a claim as verified.'],
  ['A permit has a dependency', 'Permit-41 depends on revision 1 of a specific claim.'],
  [
    'The test missed a case',
    'With the limiter disabled the original test passes. Only the corrected test checks excess requests.',
  ],
  [
    'History survives the defect',
    'The result is still recorded as verified. The basis and the permit are revoked.',
  ],
  ['Execution is blocked', 'The controller refuses the request to use permit-41.'],
  [
    'The corrected test passes',
    'The enabled limiter now passes v4. Revision 2 supports a new permit. Permit-41 stays revoked.',
  ],
  ['The response is lost', 'The new operation commits, but the client cannot tell whether it succeeded.'],
  [
    'A replay resolves uncertainty',
    'Reusing the same operation returns the receipt. Only one effect occurred.',
  ],
  ['Check the outcome', 'The result of the deployment is a separate claim requiring verification.'],
  [
    'A review cannot undo the operation',
    'The second permit was consumed. The new review event preserves the original effect.',
  ],
]
function display(n) {
  document
    .querySelectorAll('[data-stage]')
    .forEach((b) => b.setAttribute('aria-pressed', Number(b.dataset.stage) === n))
  get('step-number').textContent = 'Step ' + String(n).padStart(2, '0') + ' / 10'
  get('event').textContent = notes[n - 1][0]
  get('event-text').textContent = notes[n - 1][1]
  get('excerpt').textContent = JSON.stringify(records[n - 1], null, 2)
}
document
  .querySelectorAll('[data-stage]')
  .forEach((b) => b.addEventListener('click', () => display(+b.dataset.stage)))
let scene = 0
const states = [
  [
    2,
    'Authorized',
    'The original result supports revision 1. What happens when the defect is recorded?',
    'Record the defect →',
  ],
  [
    4,
    'Revoked',
    'The old result remains verified in the log. Its basis no longer holds. Step 5 blocks the deployment.',
    'Pass a corrected test →',
  ],
  [
    6,
    'Still revoked',
    'The corrected test passes on the enabled limiter. Revision 2 can support a new permit. The old one stays revoked.',
    'Replay from the start',
  ],
]
function paint(i) {
  scene = i
  const [number, status, detail, next] = states[i]
  get('stage').textContent = 'Step ' + number + ' / 10'
  get('status').textContent = status
  get('status').classList.toggle('warn', i > 0)
  get('why').textContent = detail
  get('next').textContent = next
  if (!i) {
    get('answer').textContent = 'Make a prediction or replay the decision below.'
    document.querySelectorAll('[data-vote]').forEach((b) => b.removeAttribute('aria-pressed'))
  }
  display(number)
}
document.querySelectorAll('[data-vote]').forEach((b) =>
  b.addEventListener('click', () => {
    document.querySelectorAll('[data-vote]').forEach((x) => x.setAttribute('aria-pressed', b === x))
    get('answer').textContent =
      b.dataset.vote === 'keep'
        ? 'The saved run took the other path. A passing result can lose its authority.'
        : 'Your prediction matches the recorded decision.'
    paint(1)
  }),
)
get('next').addEventListener('click', () => paint((scene + 1) % 3))
display(1)
const strategies = {
  A: ['Check at issuance', 'The permit is issued against the evidence available at that time.'],
  B: [
    'Recheck before execution',
    'Revisit the full chain of supporting evidence with a long-lived permit.',
  ],
  C: [
    'Short-lived permits',
    'Recheck the full chain. Permits expire after five seconds on the fixture clock.',
  ],
  D: [
    'Indexed dependencies',
    'Update affected permissions when their evidence changes. Short permits still expire.',
  ],
  C_cached: [
    'Cache the resolution',
    'Reuse a previous resolution while the shared evidence epoch is unchanged.',
  ],
}
const buttons = document.querySelectorAll('[data-mode]')
buttons.forEach((b) =>
  b.addEventListener('click', () => {
    const m = b.dataset.mode
    for (const x of buttons) x.setAttribute('aria-pressed', x === b)
    get('mode').textContent = 'Mode ' + m
    const [a, f] = b.lastElementChild.textContent.split(' / ')
    get('unsafe').textContent = a
    get('blocked').textContent = f
    get('strategy').textContent = strategies[m][0]
    get('mode-text').textContent = strategies[m][1]
  }),
)
get('copy').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(get('command').textContent)
    get('copied').textContent = 'Copied'
  } catch {
    const range = document.createRange()
    range.selectNodeContents(get('command'))
    const sel = window.getSelection()
    sel.removeAllRanges()
    sel.addRange(range)
    get('copied').textContent = 'Commands selected. Use Copy on your device.'
  }
})
