export const imbalanceView = `
<section class="view imbalance" v-if="tab===4">
  <header class="view-head"><h2>偏差考核</h2><p class="muted">草案试算与正式罚没入账</p></header>
  <form class="inline-form" v-if="canDispatch" @submit.prevent="assessFormal">
    <select v-model.number="imbForm.period_id"><option v-for="p in periods" :key="p.id" :value="p.id">{{p.period_code}}</option></select>
    <input v-model.number="imbForm.assessed_mwh" type="number" step="0.01" placeholder="偏差电量"/>
    <input v-model.number="imbForm.penalty_yuan" type="number" step="0.01" placeholder="考核金额"/>
    <button class="btn warn">正式考核入账</button>
  </form>
  <div class="ledger-summary">
    <span>正式考核 {{ imbalanceSummary.formal }}</span>
    <span>影子草案 {{ imbalanceSummary.shadow }}</span>
    <span>待升正 {{ imbalanceSummary.pending_promotion }}</span>
  </div>
  <table class="data-table">
    <thead><tr><th>时段</th><th>偏差MWh</th><th>金额</th><th>锁态</th><th>性质</th><th>升正</th><th>时间</th><th>操作</th></tr></thead>
    <tbody>
      <tr v-for="a in imbalanceRows" :key="a.id" :class="a.is_formal ? 'formal' : 'draft'">
        <td>{{ a.period_code }}</td><td class="num">{{ a.assessed_mwh }}</td>
        <td class="num">{{ a.penalty_yuan }}</td>
        <td>{{ a.congestion_locked ? '已锁定' : '未锁定' }}</td>
        <td><span :class="a.is_formal ? 'pill formal' : 'pill draft'">{{ a.is_formal ? 'formal' : 'draft' }}</span></td>
        <td><span :class="a.is_formal ? 'pill formal' : 'pill draft'">{{ a.promotion_label }}</span></td>
        <td>{{ a.created_at }}</td>
        <td><button class="btn sm" v-if="canDispatch && a.promotion_state==='pending_promotion'" @click="promoteShadow(a.period_id)">升正</button></td>
      </tr>
    </tbody>
  </table>
  <p class="hint">影子草案在阻塞未锁时不得升正；正式考核区（绿）只认服务端 is_formal。</p>
</section>`;
