(() => {
  'use strict';
  const metrics = {views: '浏览量', likes: '点赞量', comments: '评论量', shares: '分享量', revenue: '收入（USD）'};
  const byId = id => document.getElementById(id);
  const isFB = Boolean(byId('dramaSocialFields'));
  const defaultChannel = isFB ? 'facebook' : 'x';

  function mount() {
    for (const level of ['drama', 'material']) {
      const sort = byId(level + 'SortBy');
      if (!sort || byId(level + 'XEffects')) continue;
      const box = document.createElement('fieldset');
      box.id = level + 'XEffects';
      box.style.cssText = 'border:1px solid #dbe4ef;border-radius:12px;padding:12px 16px;margin:12px 0;min-width:0';
      const title = document.createElement('legend');
      title.textContent = (level === 'drama' ? '短剧' : '素材') + '社媒效果';
      const label = document.createElement('label');
      label.className = 'field';
      label.textContent = '效果数据来源';
      const selector = document.createElement('select');
      selector.id = level + 'EffectChannel';
      for (const [id, name] of [['x', 'X'], ['facebook', 'Facebook'], ['all', 'X + Facebook 合计']]) {
        selector.add(new Option(name, id));
      }
      selector.value = defaultChannel;
      label.append(selector);
      const note = document.createElement('p');
      note.id = level + 'EffectNote';
      note.className = 'helper';
      note.textContent = isFB
        ? '按指标窗口内的新增表现筛选和排序（不含今天）。互动取北京日末可用快照差额，采集时间影响精度；缺少起止快照时未知，不用累计值补齐。收入按同日期范围的 UTC 发生日汇总。留空表示不限。'
        : '按所选渠道的累计表现筛选。浏览在 X 取曝光，在 Facebook 取媒体浏览。留空表示不限。';
      box.append(title, label, note);
      const percentile = document.createElement('div');
      percentile.style.cssText = 'display:flex;flex-wrap:wrap;gap:12px;margin:12px 0;align-items:end';
      const metricLabel = document.createElement('label');
      metricLabel.className = 'field';
      metricLabel.textContent = '百分比排名指标';
      const metricSelect = document.createElement('select');
      metricSelect.id = level + 'TopPercentMetric';
      for (const [id,name] of Object.entries(metrics)) metricSelect.add(new Option(name,id));
      metricLabel.append(metricSelect);
      const percentLabel = document.createElement('label');
      percentLabel.className = 'field';
      percentLabel.textContent = '各语种取前（%）';
      const percentInput = document.createElement('input');
      percentInput.id = level + 'TopPercent';
      percentInput.type = 'number';
      percentInput.min = '1'; percentInput.max = '100'; percentInput.step = '1';
      percentInput.placeholder = '留空关闭，例如 10';
      percentInput.setAttribute('aria-label', title.textContent + '各语种取前百分比');
      percentInput.addEventListener('input', updateNotes);
      percentLabel.append(percentInput);
      percentile.append(metricLabel, percentLabel);
      const percentNote = document.createElement('p');
      percentNote.className = 'helper';
      percentNote.textContent = '在模板候选内，各语种独立按指标从高到低取前 N%，数量向上取整，同分按 ID 顺序截取。先筛短剧，再将入选剧的素材按语种合并筛选；入选后沿用上方排序。';
      box.append(percentile, percentNote);
      const grid = document.createElement('div');
      grid.style.cssText = 'display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,215px),1fr));gap:10px 16px';
      for (const [metric, name] of Object.entries(metrics)) {
        sort.add(new Option('社媒' + name, 'x_' + metric));
        const group = document.createElement('div');
        const text = document.createElement('span');
        text.textContent = name;
        const range = document.createElement('div');
        range.style.cssText = 'display:flex;gap:8px;margin-top:5px';
        for (const [bound, placeholder] of [['min', '最小值'], ['max', '最大值']]) {
          const input = document.createElement('input');
          input.type = 'number';
          input.min = '0';
          input.step = metric === 'revenue' ? '0.01' : '1';
          input.id = level + '_x_' + metric + '_' + bound;
          input.placeholder = placeholder;
          input.setAttribute('aria-label', title.textContent + name + placeholder);
          input.style.cssText = 'width:48%;min-width:0;padding:8px;border:1px solid #ccd6e2;border-radius:8px';
          range.append(input);
        }
        group.append(text, range);
        grid.append(group);
      }
      box.append(grid);
      (byId(level + 'SocialFields') || sort.closest('.rule-card') || sort.parentElement.parentElement).append(box);
    }
  }

  function fill(level, data = {}) {
    mount();
    byId(level + 'EffectChannel').value = data.effect_channel || defaultChannel;
    byId(level + 'TopPercentMetric').value = data.social_top_percent?.metric || 'views';
    byId(level + 'TopPercent').value = data.social_top_percent?.percent ?? '';
    for (const metric of Object.keys(metrics)) for (const bound of ['min', 'max']) {
      const key = 'x_' + metric + '_' + bound;
      byId(level + '_' + key).value = data[key] ?? '';
    }
    updateNotes();
  }

  function updateNotes() {
    if (isFB) return;
    const windowed = ['drama','material'].some(level => Boolean(byId(level + 'TopPercent')?.value.trim()));
    for (const level of ['drama','material']) {
      const note = byId(level + 'EffectNote');
      if (note) note.textContent = windowed
        ? '已开启按语种百分比：本模板两级社媒阈值、排序和百分比统一使用指标统计窗口，不含今天。互动使用窗口快照增量，收入按相同日期范围的 UTC 发生日汇总；未知数据不以累计值或零补齐。'
        : '按所选渠道的累计表现筛选。任一级开启百分比后，两级社媒阈值、排序和百分比统一使用指标统计窗口。留空表示不限。';
    }
  }

  function read(level) {
    const data = {effect_channel: byId(level + 'EffectChannel').value};
    const percent = byId(level + 'TopPercent').value.trim();
    if (percent && (!Number.isInteger(Number(percent)) || Number(percent) < 1 || Number(percent) > 100)) {
      throw new Error('各语种取前百分比必须是 1–100 的整数');
    }
    data.social_top_percent = percent ? {metric: byId(level + 'TopPercentMetric').value, percent: Number(percent)} : null;
    for (const metric of Object.keys(metrics)) for (const bound of ['min', 'max']) {
      const key = 'x_' + metric + '_' + bound;
      data[key] = byId(level + '_' + key).value.trim() || null;
    }
    return data;
  }
  window.XEffectFields = {mount, fill, read, metrics};
  mount();
})();
