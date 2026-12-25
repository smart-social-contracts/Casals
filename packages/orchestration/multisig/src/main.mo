import Array "mo:core/Array";
import Blob "mo:core/Blob";
import Char "mo:core/Char";
import Cycles "mo:core/Cycles";
import Error "mo:core/Error";
import IC "mo:core/InternetComputer";
import List "mo:core/List";
import Map "mo:core/Map";
import Nat "mo:core/Nat";
import Nat32 "mo:core/Nat32";
import Nat8 "mo:core/Nat8";
import Principal "mo:core/Principal";
import Runtime "mo:core/Runtime";
import Text "mo:core/Text";
import Time "mo:core/Time";

import JsonParse "json_parse";
import SweepWasm "SweepWasm";
import Types "types";

persistent actor Self {
  type Capability = Types.Capability;
  type BatonAction = Types.BatonAction;
  type ProposalStatus = Types.ProposalStatus;
  type Proposal = Types.Proposal;
  type AuditEvent = Types.AuditEvent;
  type Result = Types.Result;
  type ExecuteResult = Types.ExecuteResult;
  type Timestamp = Types.Timestamp;

  // `persistent actor` makes every top-level `let` implicitly stable. These
  // two (and SWEEP_RESERVES below) shipped that way in <= 1.5.0, so on upgrade
  // they are restored from the old memory (VERSION reads "1.5.0" forever) and
  // moc refuses to drop them without a migration function (M0169). They stay,
  // unused, so plain upgrades remain compatible; the code reads the transient
  // constants that follow. Drop them with a migration in a later major.
  private let VERSION : Text = "1.6.0"; // frozen legacy stable — do not read
  private let MAX_APPLY_ITERATIONS : Nat = 50; // frozen legacy stable — do not read
  private transient let CODE_VERSION : Text = "1.8.0";
  private transient let APPLY_ITERATION_CAP : Nat = 50;
  /// What ``list_proposals`` / ``list_events`` return; the ``*_page`` reads go further back.
  private transient let LIST_LATEST : Nat = 100;
  private transient let PAGE_MAX : Nat = 200;
  /// About the most bytes of proposals one listing returns (an IC reply holds at most 2 MiB): a page ends
  /// early rather than fail, and always holds at least one proposal; ``next`` goes on from there.
  private transient let LIST_REPLY_BYTES : Nat = 1_500_000;
  /// About the most bytes one proposal may take, so that it, its result and its approvals fit one reply
  /// (2 MiB). A larger module goes through ``UpgradeCanister``, which streams it from the store by its key.
  private transient let PROPOSAL_MAX_BYTES : Nat = 1_900_000;
  /// Pending, unexpired proposals one signer may have at a time.
  private transient let OPEN_PROPOSALS_PER_SIGNER : Nat = 20;
  /// The largest argument of an ingress call, but for a signer's ``propose`` (which may carry a Baton module up
  /// to the IC's 2 MiB ingress limit).
  private transient let INGRESS_ARG_MAX : Nat = 64_000;

  private stable var signers : [Principal] = [];
  private stable var threshold : Nat = 1;
  private stable var proposal_expiry_secs : Nat = 604800;
  private stable var next_proposal_id : Nat = 0;
  // Storage up to 1.7.0, moved into ``proposals`` / ``events`` by ``postupgrade`` and left empty.
  private stable var proposal_entries : [(Nat, Proposal)] = [];
  private stable var event_log : [AuditEvent] = [];
  private stable var proposals : Map.Map<Nat, Proposal> = Map.empty();
  private stable var events : List.List<AuditEvent> = List.empty();
  /// Anyone may read proposals and events when true; otherwise only signers
  /// and controllers. ``set_public_read`` changes it.
  private stable var public_read : Bool = false;

  private func now() : Timestamp { Time.now() };

  private func log(kind : Text, detail : Text) {
    List.add(events, { at = now(); kind; detail });
  };

  private func isSigner(p : Principal) : Bool {
    Array.find<Principal>(signers, func(x) { x == p }) != null;
  };

  private func requireReader(caller : Principal) {
    if (not (public_read or isSigner(caller) or Principal.isController(caller))) {
      Runtime.trap("unauthorized: proposals and events are readable by signers and controllers only");
    };
  };

  private func validateSigners(th : Nat, ss : [Principal]) : Result {
    let m = ss.size();
    if (m == 0) { return #err("signer set cannot be empty") };
    if (th == 0 or th > m) { return #err("threshold must satisfy 1 <= n <= m") };
    for (i in ss.keys()) {
      if (Principal.isAnonymous(ss[i])) { return #err("the anonymous principal cannot be a signer") };
      for (j in ss.keys()) {
        if (i < j and ss[i] == ss[j]) { return #err("duplicate signer " # Principal.toText(ss[i])) };
      };
    };
    #ok;
  };

  /// Approvals from principals that are signers now. A signer removed by
  /// ``ManageSigners`` no longer counts toward a pending proposal.
  private func approvalCount(p : Proposal) : Nat {
    var n = 0;
    for (a in p.approvals.vals()) { if (isSigner(a)) { n += 1 } };
    n;
  };

  public shared ({ caller }) func configure(
    init_signers : [Principal],
    init_threshold : Nat,
    expiry_secs : Nat,
  ) : async Result {
    if (not Principal.isController(caller)) { return #err("only a controller may configure the multisig") };
    if (signers.size() != 0) { return #err("already configured") };
    switch (validateSigners(init_threshold, init_signers)) {
      case (#ok) {};
      case (#err(e)) { return #err(e) };
    };
    signers := init_signers;
    threshold := init_threshold;
    proposal_expiry_secs := expiry_secs;
    log("configured", Nat.toText(init_threshold));
    #ok;
  };

  private transient let STOPPED_PART_WAY : Text =
    "the action stopped part-way, and what it did before is not undone: check the target before proposing it again. ";

  system func postupgrade() {
    for ((k, v) in proposal_entries.vals()) { Map.add(proposals, Nat.compare, k, v) };
    proposal_entries := [];
    for (e in event_log.vals()) { List.add(events, e) };
    event_log := [];
    // No action runs across an upgrade: one still marked #executing never finishes, so it ends #failed.
    let stuck = List.empty<Proposal>();
    for ((_, p) in Map.entries(proposals)) { if (p.status == #executing) { List.add(stuck, p) } };
    for (p in List.values(stuck)) {
      Map.add(proposals, Nat.compare, p.id, {
        p with status = #failed;
        result = ?(STOPPED_PART_WAY # "It was still running when the committee was upgraded.");
      });
      List.add(events, { at = Time.now(); kind = "execute_failed"; detail = "proposal " # Nat.toText(p.id) # " was running at an upgrade" });
    };
    // Approvals of signers removed before this build kept their place; they are dropped once here.
    dropApprovalsOfFormerSigners();
  };

  /// Pending proposals keep only the approvals of current signers, so one removed and added again later
  /// approves anew.
  private func dropApprovalsOfFormerSigners() {
    let changed = List.empty<Proposal>();
    for ((_, p) in Map.entries(proposals)) {
      if (p.status == #pending) {
        let kept = Array.filter<Principal>(p.approvals, func(a) { isSigner(a) });
        if (kept.size() != p.approvals.size()) { List.add(changed, { p with approvals = kept }) };
      };
    };
    for (p in List.values(changed)) { Map.add(proposals, Nat.compare, p.id, p) };
  };

  private func setProposal(id : Nat, p : Proposal) {
    Map.add(proposals, Nat.compare, id, p);
  };

  private func getProposal(id : Nat) : ?Proposal {
    Map.get(proposals, Nat.compare, id);
  };

  /// Newest first: the proposals with an id below ``before`` (from the newest when null), at most
  /// ``count``; ``next`` is the ``before`` of the page after, null at the oldest.
  private func proposalsPage(before : ?Nat, count : Nat) : { proposals : [Proposal]; next : ?Nat } {
    let n = Nat.min(Nat.max(count, 1), PAGE_MAX);
    let it = switch (before) {
      case null { Map.reverseEntries(proposals) };
      case (?0) { return { proposals = []; next = null } };
      case (?b) { Map.reverseEntriesFrom(proposals, Nat.compare, b - 1 : Nat) };
    };
    let out = List.empty<Proposal>();
    var next : ?Nat = null;
    var bytes = 0;
    label page for ((k, stored) in it) {
      let p = listable(stored);
      let size = proposalBytes(p);
      if (List.size(out) == n or (List.size(out) > 0 and bytes + size > LIST_REPLY_BYTES)) {
        next := ?(k + 1);
        break page;
      };
      List.add(out, p);
      bytes += size;
    };
    { proposals = List.toArray(out); next };
  };

  private func textBytes(t : Text) : Nat { Text.encodeUtf8(t).size() };

  /// About the bytes ``p`` takes in a reply: its blobs and texts, and a margin for the rest.
  private func proposalBytes(p : Proposal) : Nat {
    let action = switch (p.action) {
      case (#UpgradeBaton(a)) { a.wasm_module.size() + a.arg.size() };
      case (#UpgradeCanister(a)) { textBytes(a.key) + a.arg.size() + a.sha256.size() };
      case (#SetPolicy(a)) { textBytes(a.policy_json) };
      case (#CallCanister(a)) { textBytes(a.method) + textBytes(a.arg_json) };
      case (#AddCommander(a)) {
        var n = 0;
        for (c in a.capabilities.vals()) { n += textBytes(c) + 8 };
        n;
      };
      case (#SetCanisterControllers(a)) { 32 * a.controllers.size() };
      case (#UpdateBatonSettings(a)) { 32 * (a.add_controllers.size() + a.remove_controllers.size()) };
      case (#ManageSigners(a)) { 32 * (a.add.size() + a.remove.size()) };
      case (#DestroyStand(a)) { textBytes(a.stand) };
      case (#DestroyCanisters(a)) { 32 * a.canister_ids.size() };
      case (#ApplySheet(a)) { textBytes(a.plan_hash) };
      case _ { 0 };
    };
    let result = switch (p.result) { case (?r) { textBytes(r) }; case null { 0 } };
    256 + action + result + 32 * p.approvals.size();
  };

  /// ``p`` as a listing gives it: in full, unless it is larger than a proposal may now be (one stored before the
  /// limit, filed by a canister signer). Then its module, arguments and texts are left out, and its result says
  /// so; it is still listed, and approved or rejected by its id.
  private func listable(p : Proposal) : Proposal {
    let size = proposalBytes(p);
    if (size <= PROPOSAL_MAX_BYTES) { return p };
    let action : BatonAction = switch (p.action) {
      case (#UpgradeBaton(a)) { #UpgradeBaton({ a with wasm_module = ("" : Blob); arg = ("" : Blob) }) };
      case (#UpgradeCanister(a)) { #UpgradeCanister({ a with arg = ("" : Blob) }) };
      case (#SetPolicy(a)) { #SetPolicy({ a with policy_json = "" }) };
      case (#CallCanister(a)) { #CallCanister({ a with arg_json = "" }) };
      case (#AddCommander(a)) { #AddCommander({ a with capabilities = [] }) };
      case (#DestroyStand(a)) { #DestroyStand({ a with stand = "" }) };
      case (#ApplySheet(a)) { #ApplySheet({ a with plan_hash = "" }) };
      case (other) { other };
    };
    {
      p with action;
      result = ?("left out of this listing: this proposal takes about " # Nat.toText(size) #
        " bytes, more than a reply holds; its module, arguments and texts are not shown here");
    };
  };

  /// The pending, unexpired proposals ``signer`` filed.
  private func openProposalsOf(signer : Principal) : Nat {
    let t = now();
    var n = 0;
    for ((_, p) in Map.entries(proposals)) {
      if (p.status == #pending and p.proposed_by == signer and t <= p.expires_at) { n += 1 };
    };
    n;
  };

  /// Newest first: the events logged before position ``before`` (from the newest when null), at most
  /// ``count``; ``next`` is the ``before`` of the page after, null at the oldest.
  private func eventsPage(before : ?Nat, count : Nat) : { events : [AuditEvent]; next : ?Nat } {
    let n = Nat.min(Nat.max(count, 1), PAGE_MAX);
    let size = List.size(events);
    let hi = switch (before) { case null { size }; case (?b) { Nat.min(b, size) } };
    let lo : Nat = if (hi > n) { hi - n } else { 0 };
    let out = List.empty<AuditEvent>();
    var i = hi;
    while (i > lo) {
      i -= 1;
      switch (List.get(events, i)) { case (?e) { List.add(out, e) }; case null {} };
    };
    { events = List.toArray(out); next = if (lo > 0) { ?lo } else { null } };
  };

  private func hasApproved(p : Proposal, signer : Principal) : Bool {
    Array.find<Principal>(p.approvals, func(x) { x == signer }) != null;
  };

  /// Store ``p``. If its current signers' approvals meet the threshold, it is
  /// stored as ``#executing`` before the first await (``async*`` runs this
  /// part in the caller's message), so a concurrent ``approve`` finds it no
  /// longer pending. Then run the action and store the outcome.
  private func runIfApproved(p : Proposal) : async* () {
    if (p.status != #pending or approvalCount(p) < threshold) {
      setProposal(p.id, p);
      return;
    };
    setProposal(p.id, { p with status = #executing });
    // executeAction runs as a message of its own: if it traps (a reply that does not decode, say), its
    // future fails here and the proposal ends #failed instead of staying #executing.
    let outcome = try { await executeAction(p.action) } catch (e) {
      #err(STOPPED_PART_WAY # JsonParse.truncate(Error.message(e), 512));
    };
    let done = switch (outcome) {
      case (#ok(r)) {
        log("executed", "proposal " # Nat.toText(p.id));
        { p with status = #executed; result = r };
      };
      case (#err(e)) {
        log("execute_failed", e);
        { p with status = #failed; result = ?e };
      };
    };
    setProposal(p.id, done);
  };

  /// Casals and Baton reply ``{"ok": true, ...}`` or ``{"ok": false, "error": "..."}``.
  private func casalsResponseOk(resp : Text) : Bool {
    JsonParse.topLevelOk(resp) == ?true;
  };

  private func batonReply(what : Text, resp : Text) : ExecuteResult {
    if (casalsResponseOk(resp)) { #ok(null) } else {
      #err(what # " refused: " # JsonParse.truncate(resp, 512));
    };
  };

  /// Escalating headroom left on a doomed canister while it deposits to
  /// the treasury. Same ladder as Casals ``DESTROY_SWEEP_RESERVES``.
  private let SWEEP_RESERVES : [Nat] = [ // frozen legacy stable — do not read
    8_000_000_000,
    16_000_000_000,
    32_000_000_000,
    64_000_000_000,
    128_000_000_000,
    256_000_000_000,
  ];
  private transient let SWEEP_RESERVE_LADDER : [Nat] = [
    8_000_000_000,
    16_000_000_000,
    32_000_000_000,
    64_000_000_000,
    128_000_000_000,
    256_000_000_000,
  ];

  /// Reinstall the tiny sweeper on ``cid`` (multisig is the controller) and
  /// deposit almost all of its cycles to the Casals treasury *before* delete.
  /// IC ``delete_canister`` burns leftovers — it does not credit the caller.
  /// Casals is never added as a controller. The sweeper replaces the canister's
  /// code and data first: if the sweep then fails, the canister is not deleted
  /// but runs the sweeper, with its cycles, until the destroy is filed again.
  private func drainToTreasury(cid : Principal, treasury : Principal) : async Result {
    if (Principal.isAnonymous(treasury) or treasury == Principal.fromActor(Self)) {
      return #err("invalid treasury");
    };
    let ic00 = actor ("aaaaa-aa") : actor {
      update_settings : shared {
        canister_id : Principal;
        settings : {
          controllers : ?[Principal];
          compute_allocation : ?Nat;
          memory_allocation : ?Nat;
          freezing_threshold : ?Nat;
        };
      } -> async ();
      install_code : shared {
        mode : { #install; #reinstall; #upgrade };
        canister_id : Principal;
        wasm_module : Blob;
        arg : Blob;
      } -> async ();
      start_canister : shared { canister_id : Principal } -> async ();
      canister_status : shared { canister_id : Principal } -> async {
        cycles : Nat;
        status : { #running; #stopping; #stopped };
        memory_size : Nat;
        settings : {
          controllers : [Principal];
          compute_allocation : Nat;
          memory_allocation : Nat;
          freezing_threshold : Nat;
        };
        idle_cycles_burned_per_day : Nat;
        module_hash : ?Blob;
        reserved_cycles : Nat;
      };
    };
    try {
      await ic00.update_settings({
        canister_id = cid;
        settings = {
          controllers = null;
          compute_allocation = null;
          memory_allocation = null;
          freezing_threshold = ?0;
        };
      });
    } catch (_) {
      return #err("update_settings failed: " # Principal.toText(cid));
    };
    try {
      await ic00.install_code({
        mode = #reinstall;
        canister_id = cid;
        wasm_module = SweepWasm.wasm;
        arg = "";
      });
    } catch (_) {
      return #err("install sweeper failed: " # Principal.toText(cid));
    };
    try { await ic00.start_canister({ canister_id = cid }) } catch (_) {};

    let sweeper = actor (Principal.toText(cid)) : actor {
      sweep : shared (Principal, Nat) -> async ();
    };
    var lastErr : Text = "sweep failed";
    for (reserve in SWEEP_RESERVE_LADDER.vals()) {
      let st = try {
        await ic00.canister_status({ canister_id = cid });
      } catch (_) {
        return #err("canister_status failed: " # Principal.toText(cid));
      };
      if (st.cycles <= reserve) {
        return #ok;
      };
      let amount = st.cycles - reserve;
      try {
        await sweeper.sweep(treasury, amount);
        log("cycles_swept", Principal.toText(cid) # " " # Nat.toText(amount));
        return #ok;
      } catch (_) {
        lastErr := "sweep failed at reserve " # Nat.toText(reserve);
      };
    };
    #err(lastErr # ": " # Principal.toText(cid));
  };

  /// Drain to ``treasury`` first, then stop + delete as this actor.
  /// Do not send after delete — leftovers are already burned.
  /// Casals is never a controller; only the multisig may call management.
  private func destroyCanistersOnIc(ids : [Principal], treasury : Principal) : async Result {
    let ic00 = actor ("aaaaa-aa") : actor {
      stop_canister : shared { canister_id : Principal } -> async ();
      delete_canister : shared { canister_id : Principal } -> async ();
    };
    for (cid in ids.vals()) {
      try {
        await ic00.stop_canister({ canister_id = cid });
      } catch (_) {
        // already stopped or not running
      };
      switch (await drainToTreasury(cid, treasury)) {
        case (#err(e)) { return #err(e) };
        case (#ok) {};
      };
      try {
        await ic00.stop_canister({ canister_id = cid });
      } catch (_) {};
      try {
        await ic00.delete_canister({ canister_id = cid });
      } catch (_) {
        return #err("delete_canister failed: " # Principal.toText(cid));
      };
    };
    #ok;
  };

  private func casalsErrorDetail(resp : Text) : Text {
    // Prefer the JSON body when present; fall back to a short label.
    if (Text.size(resp) == 0) { "casals returned empty response" } else { resp };
  };

  /// ``t`` as a JSON string, quotes included: a quote or backslash in it is escaped and a control character
  /// written as ``\u00XX``, so it stays one string whatever it holds.
  private func jsonText(t : Text) : Text {
    let hex = Text.toArray("0123456789abcdef");
    var out = "\"";
    for (c in t.chars()) {
      let n = Nat32.toNat(Char.toNat32(c));
      if (c == '\"') { out #= "\\\"" } else if (c == '\\') { out #= "\\\\" } else if (n < 0x20) {
        out #= "\\u00" # Text.fromChar(hex[n / 16]) # Text.fromChar(hex[n % 16]);
      } else { out #= Text.fromChar(c) };
    };
    out # "\"";
  };

  private func encodeCaps(caps : [Capability]) : Text {
    var first = true;
    var out = "[";
    for (c in caps.vals()) {
      if (not first) { out := out # "," };
      out := out # jsonText(c);
      first := false;
    };
    out # "]";
  };

  /// A Baton capability name: 1 to 64 of a-z, 0-9 and ``_ : . -`` (the Baton's are ``propose:managed_upgrade``
  /// and the like; it refuses any it does not know).
  private func validCapability(c : Text) : Bool {
    if (c.size() == 0 or c.size() > 64) { return false };
    for (ch in c.chars()) {
      let ok = (ch >= 'a' and ch <= 'z') or (ch >= '0' and ch <= '9') or ch == '_' or ch == ':' or ch == '.' or ch == '-';
      if (not ok) { return false };
    };
    true;
  };

  /// Why the committee does not take ``action`` (null when it does). A controller list may not be empty or name
  /// the anonymous principal: either would leave the canister controlled by no one or by anyone. To make a
  /// canister immutable on purpose, give it a blackhole canister as its only controller.
  private func actionRefusal(action : BatonAction) : ?Text {
    switch (action) {
      case (#SetCanisterControllers(a)) {
        if (a.controllers.size() == 0) {
          return ?"refusing to leave the canister without a controller; to make it immutable on purpose, give it a blackhole canister as its only controller";
        };
        for (c in a.controllers.vals()) {
          if (Principal.isAnonymous(c)) { return ?"the anonymous principal cannot be a controller" };
        };
        null;
      };
      case (#UpdateBatonSettings(a)) {
        for (c in a.add_controllers.vals()) {
          if (Principal.isAnonymous(c)) { return ?"the anonymous principal cannot be a controller" };
        };
        null;
      };
      case (#AddCommander(a)) {
        if (a.capabilities.size() == 0) { return ?"a commander needs at least one capability" };
        for (c in a.capabilities.vals()) {
          if (not validCapability(c)) { return ?("not a Baton capability: " # JsonParse.truncate(c, 64)) };
        };
        null;
      };
      case (#ApplySheet(_)) {
        ?"ApplySheet is no longer supported: the conductor has no apply method; file the change as its own action";
      };
      case _ { null };
    };
  };

  private func executeCallCanister(a : {
    canister : Principal;
    method : Text;
    arg_json : Text;
  }) : async ExecuteResult {
    let raw = try {
      await IC.call(a.canister, a.method, to_candid (a.arg_json));
    } catch (_) {
      return #err("call failed: " # Principal.toText(a.canister) # "." # a.method);
    };
    let resp : ?Text = from_candid (raw);
    switch (resp) {
      // The call ran: the proposal is executed whatever the reply holds, so nobody files it again for a reply
      // that is not text.
      case null { #ok(?("the call ran; its reply is not text (" # Nat.toText(raw.size()) # " bytes)")) };
      case (?text) { #ok(?JsonParse.truncate(text, JsonParse.MAX_RESULT_CHARS)) };
    };
  };

  /// IC ``upload_chunk`` accepts at most 1 MiB per chunk. A protocol limit,
  /// so it may stay an (implicitly stable) plain `let` like the ones above.
  private let IC_CHUNK_BYTES : Nat = 1_048_576;

  private func hexOf(b : Blob) : Text {
    let digits = "0123456789abcdef";
    let chars = Text.toArray(digits);
    var out = "";
    for (byte in b.vals()) {
      let n = Nat8.toNat(byte);
      out := out # Text.fromChar(chars[n / 16]) # Text.fromChar(chars[n % 16]);
    };
    out;
  };

  /// Split a store chunk into ``IC_CHUNK_BYTES`` pieces. Casals uploaders
  /// already write 1 MiB chunks, so this is normally the identity.
  private func splitChunk(b : Blob) : [Blob] {
    if (b.size() <= IC_CHUNK_BYTES) { return [b] };
    let bytes = Blob.toArray(b);
    var out : [Blob] = [];
    var from = 0;
    while (from < bytes.size()) {
      let to = Nat.min(from + IC_CHUNK_BYTES, bytes.size());
      out := Array.concat(out, [Blob.fromArray(Array.sliceToArray(bytes, from, to))]);
      from := to;
    };
    out;
  };

  /// Stream ``key`` out of the certified-assets store into the target's IC
  /// chunk store, then ``install_chunked_code`` pinned to ``sha256``. The
  /// multisig must be an IC controller of the target. Members handed to a
  /// Baton are upgraded through that Baton, not here. Self-upgrade is refused:
  /// the outstanding proposal call would leave an open call context.
  private func executeUpgradeCanister(a : {
    canister_id : Principal;
    store : Principal;
    key : Text;
    sha256 : Blob;
    arg : Blob;
    wasm_memory_keep : Bool;
  }) : async ExecuteResult {
    if (a.canister_id == Principal.fromActor(Self)) {
      return #err("refusing to upgrade the committee itself; bump its version in the sheet and run `casals up`");
    };
    if (a.sha256.size() != 32) { return #err("sha256 must be 32 bytes") };
    let store = actor (Principal.toText(a.store)) : actor {
      get : shared query { key : Text; accept_encodings : [Text] } -> async {
        content : Blob;
        content_type : Text;
        content_encoding : Text;
        sha256 : ?Blob;
        total_length : Nat;
      };
      get_chunk : shared query {
        key : Text;
        content_encoding : Text;
        index : Nat;
        sha256 : ?Blob;
      } -> async { content : Blob };
    };
    let ic00 = actor ("aaaaa-aa") : actor {
      upload_chunk : shared { canister_id : Principal; chunk : Blob } -> async { hash : Blob };
      clear_chunk_store : shared { canister_id : Principal } -> async ();
      install_chunked_code : shared {
        mode : {
          #install;
          #reinstall;
          #upgrade : ?{
            skip_pre_upgrade : ?Bool;
            wasm_memory_persistence : ?{ #keep; #replace };
          };
        };
        target_canister : Principal;
        store_canister : ?Principal;
        chunk_hashes_list : [{ hash : Blob }];
        wasm_module_hash : Blob;
        arg : Blob;
        sender_canister_version : ?Nat64;
      } -> async ();
    };

    let first = try {
      await store.get({ key = a.key; accept_encodings = ["identity"] });
    } catch (_) {
      return #err("store get failed: " # a.key);
    };
    switch (first.sha256) {
      case (?h) {
        if (h != a.sha256) {
          return #err("store sha256 " # hexOf(h) # " != proposed " # hexOf(a.sha256) # " for " # a.key);
        };
      };
      case null {};
    };
    if (first.content.size() == 0 or first.total_length == 0) {
      return #err("empty module in store: " # a.key);
    };

    try {
      await ic00.clear_chunk_store({ canister_id = a.canister_id });
    } catch (_) {
      return #err("clear_chunk_store failed (is the committee a controller of " # Principal.toText(a.canister_id) # "?)");
    };

    var hashes : [{ hash : Blob }] = [];
    var received : Nat = 0;
    var index : Nat = 0;
    var piece : Blob = first.content;
    label pull loop {
      for (part in splitChunk(piece).vals()) {
        let up = try {
          await ic00.upload_chunk({ canister_id = a.canister_id; chunk = part });
        } catch (_) {
          return #err("upload_chunk failed at chunk " # Nat.toText(hashes.size()));
        };
        hashes := Array.concat(hashes, [up]);
      };
      received += piece.size();
      if (received >= first.total_length) { break pull };
      index += 1;
      let next = try {
        await store.get_chunk({
          key = a.key;
          content_encoding = first.content_encoding;
          index;
          sha256 = first.sha256;
        });
      } catch (_) {
        return #err("store get_chunk " # Nat.toText(index) # " failed: " # a.key);
      };
      if (next.content.size() == 0) {
        return #err("short read from store at chunk " # Nat.toText(index));
      };
      piece := next.content;
    };
    if (received != first.total_length) {
      return #err("store length mismatch: " # Nat.toText(received) # " != " # Nat.toText(first.total_length));
    };

    let persistence : ?{ #keep; #replace } = if (a.wasm_memory_keep) { ?#keep } else { null };
    try {
      await ic00.install_chunked_code({
        mode = #upgrade(?{ skip_pre_upgrade = null; wasm_memory_persistence = persistence });
        target_canister = a.canister_id;
        store_canister = null;
        chunk_hashes_list = hashes;
        wasm_module_hash = a.sha256;
        arg = a.arg;
        sender_canister_version = null;
      });
    } catch (e) {
      try { await ic00.clear_chunk_store({ canister_id = a.canister_id }) } catch (_) {};
      return #err("install_chunked_code failed: " # Error.message(e));
    };
    try { await ic00.clear_chunk_store({ canister_id = a.canister_id }) } catch (_) {};
    log("upgraded", Principal.toText(a.canister_id) # " " # a.key);
    #ok(?("upgraded " # Principal.toText(a.canister_id) # " to " # a.key # " sha256=" # hexOf(a.sha256) #
      " chunks=" # Nat.toText(hashes.size())));
  };

  private func executeAction(action : BatonAction) : async ExecuteResult {
    switch (actionRefusal(action)) {
      // A proposal stored before these checks is held to them when it runs.
      case (?why) { return #err(why # "; nothing was called") };
      case null {};
    };
    switch (action) {
      case (#UpgradeCanister(a)) {
        await executeUpgradeCanister(a);
      };
      case (#UpgradeBaton(a)) {
        let ic = actor ("aaaaa-aa") : actor {
          install_code : shared {
            mode : { #install; #reinstall; #upgrade };
            canister_id : Principal;
            wasm_module : Blob;
            arg : Blob;
          } -> async ();
        };
        try {
          await ic.install_code({
            mode = #upgrade;
            canister_id = a.baton_id;
            wasm_module = a.wasm_module;
            arg = a.arg;
          });
          #ok(null);
        } catch (_) { #err("install_code failed") };
      };
      case (#UpdateBatonSettings(a)) {
        if (a.add_controllers.size() + a.remove_controllers.size() == 0) { return #ok(null) };
        let ic = actor ("aaaaa-aa") : actor {
          canister_status : shared { canister_id : Principal } -> async {
            settings : { controllers : [Principal] };
          };
          update_settings : shared {
            canister_id : Principal;
            settings : {
              controllers : ?[Principal];
              compute_allocation : ?Nat;
              memory_allocation : ?Nat;
              freezing_threshold : ?Nat;
            };
          } -> async ();
        };
        let current = try {
          (await ic.canister_status({ canister_id = a.baton_id })).settings.controllers;
        } catch (_) { return #err("canister_status failed: " # Principal.toText(a.baton_id)) };
        var next : [Principal] = [];
        for (c in Array.concat(current, a.add_controllers).vals()) {
          let removed = Array.find<Principal>(a.remove_controllers, func(r) { r == c }) != null;
          let seen = Array.find<Principal>(next, func(x) { x == c }) != null;
          if (not removed and not seen) { next := Array.concat(next, [c]) };
        };
        if (next.size() == 0) { return #err("refusing to leave the baton without a controller") };
        try {
          await ic.update_settings({
            canister_id = a.baton_id;
            settings = {
              controllers = ?next;
              compute_allocation = null;
              memory_allocation = null;
              freezing_threshold = null;
            };
          });
          #ok(null);
        } catch (_) { #err("update_settings failed") };
      };
      case (#SetCanisterControllers(a)) {
        let ic = actor ("aaaaa-aa") : actor {
          update_settings : shared {
            canister_id : Principal;
            settings : {
              controllers : ?[Principal];
              compute_allocation : ?Nat;
              memory_allocation : ?Nat;
              freezing_threshold : ?Nat;
            };
          } -> async ();
        };
        try {
          await ic.update_settings({
            canister_id = a.canister_id;
            settings = {
              controllers = ?a.controllers;
              compute_allocation = null;
              memory_allocation = null;
              freezing_threshold = null;
            };
          });
          #ok(null);
        } catch (_) { #err("update_settings failed") };
      };
      case (#AddCommander(a)) {
        let baton = actor (Principal.toText(a.baton_id)) : actor {
          add_commander : shared Text -> async Text;
        };
        let payload = "{\"principal\":\"" # Principal.toText(a.commander) # "\",\"capabilities\":" #
          encodeCaps(a.capabilities) # "}";
        try {
          batonReply("add_commander", await baton.add_commander(payload));
        } catch (_) { #err("add_commander failed") };
      };
      case (#RemoveCommander(a)) {
        let baton = actor (Principal.toText(a.baton_id)) : actor {
          remove_commander : shared Text -> async Text;
        };
        try {
          batonReply("remove_commander", await baton.remove_commander(Principal.toText(a.commander)));
        } catch (_) { #err("remove_commander failed") };
      };
      case (#SetPolicy(p)) {
        let baton = actor (Principal.toText(p.baton_id)) : actor {
          set_commander_policy : shared Text -> async Text;
        };
        try {
          let r = batonReply("set_commander_policy", await baton.set_commander_policy(p.policy_json));
          switch (r) { case (#ok(_)) { log("set_policy", p.policy_json) }; case (#err(_)) {} };
          r;
        } catch (_) { #err("set_commander_policy failed") };
      };
      case (#ManageSigners(a)) {
        var ss = signers;
        for (p in a.add.vals()) {
          if (Array.find<Principal>(ss, func(x) { x == p }) == null) {
            ss := Array.concat(ss, [p]);
          };
        };
        var filtered : [Principal] = [];
        for (p in ss.vals()) {
          var removed = false;
          for (r in a.remove.vals()) { if (r == p) { removed := true } };
          if (not removed) { filtered := Array.concat(filtered, [p]) };
        };
        let th = switch (a.new_threshold) { case (?t) t; case null threshold };
        switch (validateSigners(th, filtered)) {
          case (#ok) {
            signers := filtered;
            threshold := th;
            dropApprovalsOfFormerSigners();
            #ok(null);
          };
          case (#err(e)) { #err(e) };
        };
      };
      case (#DestroyStand(a)) {
        // The conductor's stand_destroy drains each canister to the treasury before any IC delete.
        // This action does not call delete_canister itself.
        let casals = actor (Principal.toText(a.casals_backend)) : actor {
          stand_destroy : shared Text -> async Text;
        };
        let payload = "{\"stand\":" # jsonText(a.stand) # "}";
        try {
          let resp = await casals.stand_destroy(payload);
          if (casalsResponseOk(resp)) { #ok(null) } else { #err(casalsErrorDetail(resp)) };
        } catch (_) { #err("stand_destroy failed") };
      };
      case (#DestroyCanister(a)) {
        switch (await destroyCanistersOnIc([a.canister_id], a.casals_backend)) {
          case (#ok) { #ok(null) };
          case (#err(e)) { #err(e) };
        };
      };
      case (#DestroyCanisters(a)) {
        switch (await destroyCanistersOnIc(a.canister_ids, a.casals_backend)) {
          case (#ok) { #ok(null) };
          case (#err(e)) { #err(e) };
        };
      };
      case (#ApplySheet(_)) {
        // Kept so that proposals of this kind stored before still load; it no longer runs.
        #err("ApplySheet is no longer supported: the conductor has no apply method; nothing was called");
      };
      case (#CallCanister(a)) {
        await executeCallCanister(a);
      };
    };
  };

  /// Which ingress calls the committee takes (and pays for): ``propose``, ``approve`` and ``reject`` from its
  /// signers, ``configure`` and ``set_public_read`` from its controllers, and a read called as an update from
  /// those who may read; every argument but a ``propose``'s at most ``INGRESS_ARG_MAX`` bytes. Query calls and
  /// calls from canisters are not inspected; each method checks its caller as well.
  system func inspect({
    caller : Principal;
    arg : Blob;
    msg : {
      #approve : Any;
      #configure : Any;
      #cycles_balance : Any;
      #default_proposal_expiry_secs : Any;
      #get_proposal : Any;
      #get_public_read : Any;
      #list_events : Any;
      #list_events_page : Any;
      #list_proposals : Any;
      #list_proposals_page : Any;
      #list_signers : Any;
      #propose : Any;
      #reject : Any;
      #set_public_read : Any;
      #version : Any;
    };
  }) : Bool {
    let small = arg.size() <= INGRESS_ARG_MAX;
    switch (msg) {
      case (#propose _) { isSigner(caller) }; // the IC holds an ingress argument to 2 MiB
      case (#approve _ or #reject _) { small and isSigner(caller) };
      case (#configure _ or #set_public_read _) { small and Principal.isController(caller) };
      case _ { small and (public_read or isSigner(caller) or Principal.isController(caller)) };
    };
  };

  public query func default_proposal_expiry_secs() : async Nat {
    proposal_expiry_secs;
  };

  public shared ({ caller }) func propose(action : BatonAction, expiry_secs : ?Nat) : async Nat {
    assert (isSigner(caller));
    switch (actionRefusal(action)) { case (?why) { Runtime.trap(why) }; case null {} };
    if (openProposalsOf(caller) >= OPEN_PROPOSALS_PER_SIGNER) {
      Runtime.trap("a signer may have at most " # Nat.toText(OPEN_PROPOSALS_PER_SIGNER) #
        " open proposals; let some be decided, rejected or expire first");
    };
    let id = next_proposal_id;
    next_proposal_id += 1;
    let secs = switch (expiry_secs) {
      case (?s) {
        assert (s > 0);
        s;
      };
      case null { proposal_expiry_secs };
    };
    let p : Proposal = {
      id;
      action;
      proposed_by = caller;
      approvals = [caller];
      status = #pending;
      created_at = now();
      expires_at = now() + secs * 1_000_000_000;
      result = null;
    };
    if (proposalBytes(p) > PROPOSAL_MAX_BYTES) {
      Runtime.trap("a proposal takes at most about " # Nat.toText(PROPOSAL_MAX_BYTES) # " bytes; " #
        "for a larger module use UpgradeCanister, which streams it from the store by its key");
    };
    log("proposed", Nat.toText(id));
    await* runIfApproved(p);
    id;
  };

  public shared ({ caller }) func approve(proposal_id : Nat) : async Result {
    assert (isSigner(caller));
    switch (getProposal(proposal_id)) {
      case null { #err("unknown proposal") };
      case (?p) {
        if (p.status != #pending) return #err("proposal not pending");
        if (now() > p.expires_at) {
          setProposal(proposal_id, { p with status = #expired });
          return #err("proposal expired");
        };
        if (hasApproved(p, caller)) return #err("already approved");
        let updated = {
          p with approvals = Array.concat(p.approvals, [caller]);
        };
        log("approved", Nat.toText(proposal_id));
        await* runIfApproved(updated);
        #ok;
      };
    };
  };

  public shared ({ caller }) func reject(proposal_id : Nat) : async Result {
    assert (isSigner(caller));
    switch (getProposal(proposal_id)) {
      case null { #err("unknown proposal") };
      case (?p) {
        if (p.status != #pending) return #err("proposal not pending");
        setProposal(proposal_id, { p with status = #rejected });
        log("rejected", Nat.toText(proposal_id));
        #ok;
      };
    };
  };

  public shared query ({ caller }) func get_proposal(proposal_id : Nat) : async ?Proposal {
    requireReader(caller);
    getProposal(proposal_id);
  };

  /// The newest ``LIST_LATEST`` proposals, newest first; ``list_proposals_page`` goes further back.
  public shared query ({ caller }) func list_proposals() : async [Proposal] {
    requireReader(caller);
    proposalsPage(null, LIST_LATEST).proposals;
  };

  public shared query ({ caller }) func list_proposals_page(before : ?Nat, count : Nat) : async {
    proposals : [Proposal];
    next : ?Nat;
  } {
    requireReader(caller);
    proposalsPage(before, count);
  };

  /// Public: the conductor plans against the signer set after it handed the
  /// multisig its own controllers, when it is neither a signer nor a controller.
  public query func list_signers() : async { signers : [Principal]; threshold : Nat } {
    { signers; threshold };
  };

  /// The newest ``LIST_LATEST`` events, oldest first; ``list_events_page`` goes further back.
  public shared query ({ caller }) func list_events() : async [AuditEvent] {
    requireReader(caller);
    Array.reverse(eventsPage(null, LIST_LATEST).events);
  };

  public shared query ({ caller }) func list_events_page(before : ?Nat, count : Nat) : async {
    events : [AuditEvent];
    next : ?Nat;
  } {
    requireReader(caller);
    eventsPage(before, count);
  };

  public query func get_public_read() : async Bool {
    public_read;
  };

  /// Controller-only; ``arg`` is ``true`` or ``false``. Text in and out so the
  /// committee, its own controller, can set it through a ``CallCanister``
  /// proposal on itself.
  public shared ({ caller }) func set_public_read(arg : Text) : async Text {
    if (not Principal.isController(caller)) {
      return "{\"ok\":false,\"error\":\"only a controller may set public_read\"}";
    };
    let v = Text.trim(arg, #predicate(func(c : Char) : Bool { c == ' ' or c == '\"' or c == '\n' }));
    if (v == "true") { public_read := true } else if (v == "false") { public_read := false } else {
      return "{\"ok\":false,\"error\":\"expected true or false\"}";
    };
    log("public_read", v);
    "{\"ok\":true,\"public_read\":" # v # "}";
  };

  /// Public cycle balance — used by the create/destroy lock to prove
  /// reclaimed cycles did not stay on this canister after DestroyCanisters.
  public query func cycles_balance() : async Nat {
    Cycles.balance();
  };

  public query func version() : async Text {
    CODE_VERSION;
  };
};
