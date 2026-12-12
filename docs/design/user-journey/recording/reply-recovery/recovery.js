class RecoveryMethods {
  rrInit() {
    this._rrKey =
      "mobe-film6-submit:v1:" +
      location.pathname +
      ":" +
      this._dec8Viewer +
      ":" +
      (this.state.org || "");
    const empty = {
      version: 1,
      mode: "lost-ack",
      online: true,
      attempts: {},
      drafts: {},
      ledger: {},
      queries: [],
    };
    try {
      const saved = JSON.parse(localStorage.getItem(this._rrKey) || "null");
      this._rr = saved?.version === 1 ? saved : empty;
    } catch {
      this._rr = empty;
    }
    const postId = this._rr.activePost || "film5-initial-post";
    const draft = this._rr.drafts[postId];
    const attempt = this._rr.attempts[postId];
    if (draft || (attempt && attempt.status !== "sent"))
      Object.assign(this.state, {
        replyOpen: postId,
        replyDraftPost: postId,
        replyDraft:
          attempt && attempt.status !== "sent" ? attempt.text : draft.text,
        replyTarget: draft?.target || null,
      });
  }
  rrStore(next) {
    try {
      localStorage.setItem(this._rrKey, JSON.stringify(next));
      this._rr = next;
      return true;
    } catch {
      this.flash("本机保存失败。原文仍保留，请检查存储空间。");
      return false;
    }
  }
  rrClone() {
    return JSON.parse(JSON.stringify(this._rr));
  }
  rrAfterUpdate() {
    if (!this._rr) return;
    const next = this.rrClone();
    let changed = false;
    for (const a of Object.values(next.attempts)) {
      const post = this.state.posts.find((p) => p.id === a.postId);
      if (
        a.status !== "sent" &&
        a.status !== "blocked" &&
        !this.rrAllowed(post)
      ) {
        a.status = "blocked";
        a.reason = this.withdrawn(post)
          ? "这条动态已删除。原文仍保留。"
          : "回复权限已失效。原文仍保留。";
        changed = true;
      }
    }
    if (changed && this.rrStore(next)) this.forceUpdate();
  }
  rrMount() {
    this.rrAutoRestore();
    this.rrProject();
    window.MobeReplyRecovery = Object.freeze({
      snapshot: () =>
        JSON.parse(
          JSON.stringify(
            Object.assign(
              { viewer: this._dec8Viewer, org: this.state.org },
              this._rr,
            ),
          ),
        ),
    });
  }
  rrDraft(text) {
    const next = this.rrClone(),
      postId = this.state.replyDraftPost;
    next.activePost = postId;
    if (postId) next.drafts[postId] = { text, target: this.state.replyTarget };
    if (this.rrStore(next)) this.setState({ replyDraft: text });
  }
  rrAllowed(post) {
    return (
      !!post &&
      !this.withdrawn(post) &&
      this.state.org === "Acme" &&
      this.canUseSource(post.conv)
    );
  }
  rrProject() {
    const deliveries = Object.values(this._rr.ledger).filter(
      (a) => a.confirmed,
    );
    const nextThreads = Object.assign({}, this.state.threads);
    let changed = false;
    const increments = {};
    deliveries.forEach((a) => {
      const p = this.state.posts.find((p) => p.id === a.postId);
      if (!this.rrAllowed(p)) return;
      const message = this._rr.ledger[a.id],
        th = nextThreads[a.conv] || [];
      if (!th.some((m) => m.id === a.messageId)) {
        nextThreads[a.conv] = th.concat({
          id: a.messageId,
          from: "me",
          text: a.text,
          quote: a.quote,
          replyPostId: a.postId,
          submissionId: a.id,
          time: "刚刚",
        });
        increments[a.postId] = (increments[a.postId] || 0) + 1;
        changed = true;
      }
    });
    if (changed)
      this.setState({
        threads: nextThreads,
        posts: this.state.posts.map((p) =>
          increments[p.id]
            ? Object.assign({}, p, { replies: p.replies + increments[p.id] })
            : p,
        ),
      });
  }
  rrSend(post) {
    const prior = this._rr.attempts[post.id];
    if (prior && prior.status !== "sent") return;
    if (!this.rrAllowed(post)) return this.flash("当前无法回复。原文仍保留。");
    const text = this.state.replyDraft.trim();
    if (!text) return;
    const source = (this.state.threads[post.conv] || [])[post.mid],
      target = this.state.replyTarget;
    const quote =
      target?.postId === post.id
        ? target.ref
        : source && { conv: post.conv, id: source.id };
    if (!quote || !this.quoteInfo(quote))
      return this.flash("引用内容暂不可用。原文仍保留。");
    const next = this.rrClone(),
      id = "submit-" + crypto.randomUUID();
    const a = {
      id,
      postId: post.id,
      conv: post.conv,
      text,
      quote,
      messageId: "reply-" + id,
      status: "pending",
      mode: next.mode,
      createdAt: Date.now(),
    };
    next.activePost = post.id;
    next.attempts[post.id] = a;
    next.drafts[post.id] = { text, target };
    if (next.mode === "normal" && next.online) {
      next.ledger[id] = Object.assign({}, a, { confirmed: true });
      a.status = "sent";
      delete next.drafts[post.id];
    } else {
      if (next.mode === "lost-ack" && next.online)
        next.ledger[id] = Object.assign({}, a);
      next.online = false;
    }
    if (!this.rrStore(next)) return;
    if (a.status === "sent") {
      this.setState(
        { replyDraft: "", replyOpen: null, replyTarget: null },
        () => {this.rrProject();this.flash("已确认发送");},
      );
    } else {this.forceUpdate();this.rrAutoRestore();}
  }
  rrQuery(postId) {
    const next = this.rrClone(),
      a = next.attempts[postId];
    if (!a || a.status === "sent") return;
    const post = this.state.posts.find((p) => p.id === postId);
    next.queries.push({
      submissionId: a.id,
      at: Date.now(),
      online: next.online,
    });
    if (!this.rrAllowed(post)) {
      a.status = "blocked";
      a.reason = this.withdrawn(post)
        ? "这条动态已删除。原文仍保留。"
        : "回复权限已失效。原文仍保留。";
    } else if (!next.online) {
      a.status = "pending";
    } else if (next.ledger[a.id]) {
      next.ledger[a.id].confirmed = true;
      a.status = "sent";
      delete next.drafts[postId];
    } else if (a.mode === "unverifiable") {
      a.status = "pending";
    } else {
      a.status = "not-written";
    }
    if (!this.rrStore(next)) return;
    if (a.status === "sent")
      this.setState(
        { replyOpen: null, replyDraft: "", replyTarget: null },
        () => {this.rrProject();this.flash("已确认发送");},
      );
    else this.forceUpdate();
  }
  rrAutoRestore() {
    clearTimeout(this._rrTimer);
    const pending=Object.values(this._rr.attempts).some(a=>a.status==="pending" && a.mode==="lost-ack");
    if(pending&&!this._rr.online)this._rrTimer=setTimeout(()=>this.rrReconnect(),8000);
  }
  rrReconnect() {
    const next = this.rrClone();
    next.online = true;
    if (!this.rrStore(next)) return;
    Object.keys(next.attempts).forEach((id) => this.rrQuery(id));
    this.forceUpdate();
  }
  rrRetry(postId) {
    const previous = this._rr.attempts[postId],
      post = this.state.posts.find((p) => p.id === postId);
    if (!previous || previous.status !== "not-written" || !this._rr.online)
      return;
    if (!this.rrAllowed(post)) return this.rrQuery(postId);
    const next = this.rrClone(),
      a = next.attempts[postId];
    if (!next.ledger[a.id])
      next.ledger[a.id] = Object.assign({}, a, { confirmed: true });
    a.status = "sent";
    delete next.drafts[postId];
    if (this.rrStore(next))
      this.setState(
        { replyDraft: "", replyOpen: null, replyTarget: null },
        () => {this.rrProject();this.flash("已确认发送");},
      );
  }
  rrSetMode(mode) {
    const next = this.rrClone();
    next.mode = mode;
    if (this.rrStore(next)) this.forceUpdate();
  }
  rrDisconnect() {
    const next = this.rrClone();
    next.online = false;
    if (this.rrStore(next)) this.forceUpdate();
  }
  rrRevoke() {
    const entity = this.state.ents.design;
    const ents = Object.assign({}, this.state.ents, {
      design: Object.assign({}, entity, {
        members: entity.members.filter((m) => m !== "me"),
      }),
    });
    this.setState({ ents }, () => {
      this.dec8Save(this.state);
      this.persistFeedState();
    });
  }
  rrVals(vals) {
    const attempts = this._rr?.attempts || {},
      activePost = this._rr?.activePost || "film5-initial-post",
      a = attempts[activePost];
    const describe = (a) =>
      a.status === "sent"
        ? "已确认发送"
        : a.status === "not-written"
          ? "确认未写入，可手动重试。"
          : a.status === "blocked"
            ? a.reason
            : "连接中断，正在等待确认";
    vals.recoveryOnline = !!this._rr?.online;
    vals.recoveryConnection = vals.recoveryOnline
      ? "模拟连接正常"
      : "模拟连接已中断";
    vals.recoveryMode = this._rr?.mode;
    vals.recoverySetMode = (ev) => this.rrSetMode(ev.target.value);
    vals.recoveryDisconnect = () => this.rrDisconnect();
    vals.recoveryReconnect = () => this.rrReconnect();
    vals.recoveryRevoke = () => this.rrRevoke();
    vals.recoveryHasAttempt = !!a && a.status !== "sent";
    vals.recoveryGlobalText = a && a.status !== "sent" ? a.text : "";
    vals.recoveryGlobalStatus = a ? describe(a) : "尚未提交回复。";
    vals.recoveryGlobalId = a?.id || "";
    vals.recoveryGlobalQuery = () => this.rrQuery(activePost);
    vals.recoveryGlobalCanQuery = !!a && a.status === "pending";
    vals.recoveryReset = () => {
      if (confirm("重置本次模拟？回复、草稿和模拟连接记录将清空。")) {
        for (const key of Object.keys(localStorage))
          if (key.startsWith("mobe-film6-")) localStorage.removeItem(key);
        location.href = location.pathname;
      }
    };
    vals.posts = vals.posts.map((p) => {
      const a = attempts[p.id],
        draft = this._rr.drafts[p.id];
      p.toggleReply = (ev) => {
        ev.stopPropagation();
        const pending = a && a.status !== "sent";
        this.setState({
          replyOpen: this.state.replyOpen === p.id ? null : p.id,
          replyDraftPost: p.id,
          replyDraft: pending ? a.text : draft?.text || "",
          replyTarget: pending ? null : draft?.target || null,
        });
      };
      return Object.assign({}, p, {
        recoveryVisible: !!a && a.status !== "sent",
        recoveryHasText: !!a && a.status !== "sent" && a.status !== "pending",
        recoveryStatus: a ? describe(a) : "",
        recoveryText: a?.text || "",
        recoveryId: a?.id || "",
        recoveryState: a?.status || "",
        recoveryLocked: !!a && a.status !== "sent",
        recoveryCanQuery: !!a && a.status === "pending",
        recoveryCanRetry:
          !!a &&
          a.status === "not-written" &&
          this._rr.online &&
          this.rrAllowed(this.state.posts.find((post) => post.id === p.id)),
        recoveryQuery: (ev) => {
          ev.stopPropagation();
          this.rrQuery(p.id);
        },
        recoveryRetry: (ev) => {
          ev.stopPropagation();
          this.rrRetry(p.id);
        },
      });
    });
    return vals;
  }
}
