// The conductor's Candid interface: every method takes and returns JSON text.

const QUERIES = [
  'orchestra_get', 'orchestra_events', 'orchestra_resolve', 'orchestra_export', 'content_status', 'wasm_list',
  'grant_list', 'cycles_get', 'subnet_list', 'stand_release_preview', 'deployment_get', 'upload_get',
  'monitor_key_get',
];
const UPDATES = [
  'orchestra_up', 'orchestra_set', 'monitor_key_rotate', 'alias_set', 'me_set', 'contact_remove', 'section_create', 'section_set', 'section_delete',
  'stand_create', 'stand_set', 'stand_delete', 'stand_destroy', 'canister_create', 'canister_register',
  'canister_set', 'canister_upgrade', 'canister_controllers', 'canister_start', 'canister_stop',
  'canister_snapshot', 'canister_snapshots', 'canister_logs', 'canister_restore', 'canister_delete', 'canister_destroy', 'canister_browse',
  'deployment_start', 'deployment_undo', 'content_deploy', 'wasm_upload_begin', 'wasm_upload_end', 'wasm_authorize', 'wasm_revoke', 'grant_set',
  'grant_remove', 'grant_claim', 'call_canister', 'baton_get', 'baton_action', 'baton_propose_upgrade', 'baton_propose_content',
  'baton_propose_release', 'baton_propose_restore', 'baton_release_settle', 'baton_abort', 'baton_sync',
  'cycles_refresh', 'cycles_top_up', 'cycles_send', 'upload_start', 'upload_item', 'upload_finish',
];

export const idlFactory = ({ IDL }: { IDL: any }) =>
  IDL.Service(Object.fromEntries([
    ...QUERIES.map((m) => [m, IDL.Func([IDL.Text], [IDL.Text], ['query'])]),
    ...UPDATES.map((m) => [m, IDL.Func([IDL.Text], [IDL.Text], [])]),
  ]));
