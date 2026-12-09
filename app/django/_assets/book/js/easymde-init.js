(function () {
  function initEasyMDE() {
    if (typeof window.EasyMDE === 'undefined') {
      return;
    }
    var textareas = document.querySelectorAll('textarea[data-easymde="true"]');
    textareas.forEach(function (textarea) {
      if (textarea.dataset.easymdeInitialized === 'true') {
        return;
      }
      textarea.dataset.easymdeInitialized = 'true';
      new window.EasyMDE({
        element: textarea,
        spellChecker: false,
        forceSync: true,
        status: ['lines', 'words', 'cursor'],
        toolbar: [
          'undo', 'redo', '|',
          'bold', 'italic', 'strikethrough', 'heading', '|',
          'quote', 'unordered-list', 'ordered-list', 'horizontal-rule', '|',
          'link', 'code', 'table', '|',
          'preview', 'side-by-side', 'fullscreen', '|',
          'guide',
        ],
      });
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initEasyMDE);
  } else {
    initEasyMDE();
  }
})();
