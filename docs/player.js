{
  const dialog = document.getElementById('film')
  const video = dialog.querySelector('video')
  const links = Array.from(document.querySelectorAll('a[data-film]'))
  const activeLink = () => links.find((link) => '#' + link.id === location.hash)

  function showFilm(link) {
    const key = link.dataset.film
    const walkthrough = key === 'walkthrough'
    dialog.dataset.format = key
    document.getElementById('film-title').textContent = walkthrough ? 'Walkthrough' : 'Overview'
    video.poster = walkthrough ? 'media/walkthrough.jpg' : 'media/landscape.jpg'
    video.src = link.href
    video.querySelector('track').src = 'media/' + key + '.vtt'
    if (!dialog.open) dialog.showModal()
  }

  if (typeof dialog.showModal === 'function') {
    for (const link of links) {
      link.setAttribute('aria-haspopup', 'dialog')
      link.addEventListener('click', (event) => {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
        event.preventDefault()
        showFilm(link)
        video.play().catch(() => {
          // Native playback controls remain available if autoplay is blocked.
        })
      })
    }

    dialog.addEventListener('close', () => {
      video.pause()
      video.removeAttribute('src')
      video.querySelector('track').removeAttribute('src')
      video.load()
      const link = activeLink()
      if (link) {
        history.replaceState(history.state, '', location.pathname + location.search)
        link.focus({ preventScroll: true })
      }
    })
    dialog.addEventListener('click', (event) => {
      if (event.target === dialog) dialog.close()
    })

    function followLink() {
      const link = activeLink()
      if (link) showFilm(link)
      else if (dialog.open) dialog.close()
    }
    window.addEventListener('hashchange', followLink)
    followLink()
  }
}
