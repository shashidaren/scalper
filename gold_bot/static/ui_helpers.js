(function (root) {
  'use strict';

  function esc(value) {
    return String(value ?? '—').replace(/[&<>"']/g, ch => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function number(value, digits = 2) {
    if (value == null || !Number.isFinite(Number(value))) return '—';
    return Number(value).toFixed(digits);
  }

  function signed(value, digits = 2) {
    if (value == null || !Number.isFinite(Number(value))) return '—';
    const n = Number(value);
    return `${n >= 0 ? '+' : ''}${n.toFixed(digits)}`;
  }

  function priceDigits(pointSize) {
    const point = Number(pointSize || 0.01);
    if (!Number.isFinite(point) || point <= 0) return 2;
    const text = point.toFixed(8).replace(/0+$/, '').replace(/\.$/, '');
    return Math.max(0, Math.min(6, (text.split('.')[1] || '').length));
  }

  function formatPrice(value, pointSize) {
    if (value == null || !Number.isFinite(Number(value))) return '—';
    return Number(value).toFixed(priceDigits(pointSize));
  }

  function timeText(value) {
    return value ? String(value).replace('T', ' ').slice(0, 19) : '—';
  }

  const api = {esc, number, signed, priceDigits, formatPrice, timeText};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.GoldUI = api;
})(typeof window !== 'undefined' ? window : globalThis);
