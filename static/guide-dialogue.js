for (const dialogue of document.querySelectorAll('[data-dialogue]')) {
  const messages = Array.from(dialogue.querySelectorAll('ol > li'));
  const previous = dialogue.querySelector('[data-prev]');
  const next = dialogue.querySelector('[data-next]');
  const nextLabel = next.textContent;
  let position = 0;

  function show(index) {
    position = index;
    messages.forEach((message, i) => { message.hidden = i !== position; });
    previous.disabled = position === 0;
    next.textContent = position === messages.length - 1 ? next.dataset.again : nextLabel;
    dialogue.querySelector('[data-position]').textContent = (position + 1) + ' / ' + messages.length;
  }

  previous.addEventListener('click', () => show(position - 1));
  next.addEventListener('click', () => show((position + 1) % messages.length));
  show(0);
  dialogue.dataset.ready = '';
  dialogue.querySelector('.dialogue-controls').hidden = false;
}
