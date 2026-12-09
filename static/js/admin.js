// Confirmation avant suppression (pas de JS inline : la politique de sécurité l'interdit)
document.querySelectorAll('form[data-confirm]').forEach(form => {
  form.addEventListener('submit', e => {
    if (!window.confirm(form.dataset.confirm)) e.preventDefault();
  });
});
