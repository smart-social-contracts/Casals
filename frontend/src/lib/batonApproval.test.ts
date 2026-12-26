import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
  approvalWeight,
  batonApprovalProgressView,
  batonCanApproveAction,
  batonEligibleApprovers,
  effectiveApprovalPolicy,
  policyToSave,
  samePolicy,
  SUBMIT_APPROVAL,
} from './batonApproval.ts';

const TOP = 'aaaaa-aa';
const A = 'ryjl3-tyaaa-aaaaa-aaaba-cai';
const B = 'r7inp-6aaaa-aaaaa-aaabq-cai';
const C = 'rrkah-fqaaa-aaaaa-aaaaq-cai';
const vote = [SUBMIT_APPROVAL];

const config = {
  top_commander: TOP,
  upgrade_approval_policy: { threshold: 1, eligible: [], required: [] },
  controller_grant_approval_policy: { threshold: 3, eligible: [], required: [] },
};

describe('the policy of the action\'s kind', () => {
  it('a controller grant is counted against the controller-grant policy, not the upgrade one', () => {
    const grant = { action_id: 'g', action_type: 'controller_grant', status: 'PENDING', approvals: [A], payload: {} };
    const p = batonApprovalProgressView(grant, config, [{ principal: A, capabilities: vote }]);
    assert.equal(p.threshold, 3);
    assert.equal(p.quorumMet, false);
    assert.equal(p.policyKind, 'controller grant');
  });

  it('without a configured grant policy, a grant needs two weighed approvals, as the Baton defaults', () => {
    const grant = { action_id: 'g', action_type: 'controller_grant', status: 'PENDING', approvals: [A], payload: {} };
    assert.equal(batonApprovalProgressView(grant, { top_commander: TOP }, [{ principal: A, capabilities: vote }]).threshold, 2);
  });

  it('a proposal\'s own policy applies to it', () => {
    const up = { action_id: 'u', status: 'PENDING', approvals: [], payload: { approval_policy: { threshold: 2, eligible: [A, B], required: [A] } } };
    assert.deepEqual(effectiveApprovalPolicy(config, up), { threshold: 2, eligible: [A, B], required: [A] });
  });
});

describe('approvals are weighed', () => {
  const commanders = [{ principal: A, capabilities: vote, weight: 2 }, { principal: B, capabilities: vote }, { principal: C, capabilities: ['propose:managed_upgrade'] }];

  it('a commander of weight 2 meets a threshold of 2 alone', () => {
    const up = { action_id: 'u', status: 'PENDING', approvals: [A], payload: { approval_policy: { threshold: 2, eligible: [], required: [] } } };
    const p = batonApprovalProgressView(up, config, commanders);
    assert.equal(p.approvalCount, 1);
    assert.equal(p.approvalWeight, 2);
    assert.equal(p.quorumMet, true);
  });

  it('two approvals of weight 1 do not meet a threshold of 3', () => {
    const up = { action_id: 'u', status: 'PENDING', approvals: [B, B.toUpperCase()], payload: { approval_policy: { threshold: 3, eligible: [], required: [] } } };
    assert.equal(batonApprovalProgressView(up, config, commanders).quorumMet, false);
  });

  it('an approver who is no longer a voting commander, or not eligible, weighs nothing', () => {
    const up = { action_id: 'u', status: 'PENDING', approvals: [A, C, 'gone-principal'], payload: {} };
    assert.equal(approvalWeight(up, commanders, { threshold: 1, eligible: [], required: [] }), 2);
    assert.equal(approvalWeight(up, commanders, { threshold: 1, eligible: [B], required: [] }), 0);
  });

  it('a required approver still missing keeps the quorum unmet, whatever the weight', () => {
    const up = { action_id: 'u', status: 'PENDING', approvals: [A], payload: { approval_policy: { threshold: 1, eligible: [A, B], required: [B] } } };
    const p = batonApprovalProgressView(up, config, commanders);
    assert.equal(p.quorumMet, false);
    assert.deepEqual(p.missingRequired, [B]);
  });
});

describe('the top commander gets no bypass', () => {
  it('cannot approve unless it is a commander holding submit_approval, and is not listed as an approver', () => {
    const up = { action_id: 'u', status: 'PENDING', approvals: [], payload: {} };
    assert.equal(batonCanApproveAction(TOP, up, config, []), false);
    assert.deepEqual(batonEligibleApprovers(config, []), []);
    assert.equal(batonCanApproveAction(TOP, up, config, [{ principal: TOP, capabilities: vote }]), true);
  });

  it('an approval it records without being a voting commander counts for nothing', () => {
    const up = { action_id: 'u', status: 'PENDING', approvals: [TOP], payload: {} };
    assert.equal(batonApprovalProgressView(up, config, []).quorumMet, false);
  });
});

describe('the settings panel sends the approval policy only when it changed, and as stored', () => {
  const stored = { threshold: 2, eligible: [TOP, 'bbbbb-bb', 'ccccc-cc'], required: ['bbbbb-bb'] };

  it('a Save of another setting sends no policy, whatever the order, case or repeats in the fields', () => {
    assert.equal(policyToSave(stored, { threshold: '2', eligible: ['ccccc-cc', 'BBBBB-BB', TOP, TOP], required: ['bbbbb-bb'] }), null);
    assert.equal(policyToSave({ threshold: 1, eligible: [], required: [] }, { threshold: '1', eligible: [], required: [] }), null);
  });

  it('a changed policy keeps every principal the fields name, a voting commander or not', () => {
    assert.deepEqual(policyToSave(stored, { threshold: '3', eligible: stored.eligible, required: stored.required }),
      { threshold: 3, eligible: [TOP, 'bbbbb-bb', 'ccccc-cc'], required: ['bbbbb-bb'] });
    assert.deepEqual(policyToSave({ threshold: 1, eligible: [], required: [] }, { threshold: '1', eligible: [], required: ['bbbbb-bb'] }),
      { threshold: 1, eligible: [], required: ['bbbbb-bb'] });
  });

  it('refuses what the Baton would refuse, instead of changing the policy to fit', () => {
    assert.throws(() => policyToSave(stored, { threshold: '2', eligible: [TOP, 'bbbbb-bb'], required: ['ccccc-cc'] }),
      /required approver not in eligible list: ccccc-cc/);
    assert.throws(() => policyToSave(stored, { threshold: '3', eligible: [TOP, 'bbbbb-bb'], required: [] }), /threshold cannot exceed/);
    for (const t of ['0', '', '2x', '-1', '1.5']) {
      assert.throws(() => policyToSave(stored, { threshold: t, eligible: [], required: [] }), /threshold must be >= 1/, t);
    }
  });

  it('two policies are the same with the same threshold and the same principals in each list', () => {
    assert.equal(samePolicy(stored, { threshold: 2, eligible: ['CCCCC-CC', 'bbbbb-bb', TOP], required: ['bbbbb-bb'] }), true);
    assert.equal(samePolicy(stored, { ...stored, threshold: 1 }), false);
    assert.equal(samePolicy(stored, { ...stored, required: [] }), false);
    assert.equal(samePolicy(stored, { ...stored, eligible: [] }), false);
  });
});
