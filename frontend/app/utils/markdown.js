import { Marked } from 'marked'

// Turns a chat message written in Markdown into HTML that is safe to put on the page.
// A message is text from a model or a user, so nothing in it may become markup of its own:
// HTML in the message is shown as text, a link is kept only when it goes to a web or mail address,
// and an image is shown as its description, so that reading a message never makes a request.

const escapeHtml = (text) =>
  String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')

const LINK_TARGET = /^(https?:\/\/|mailto:)/i

const renderer = {
  html(token) {
    return escapeHtml(token.text)
  },
  link(token) {
    const text = this.parser.parseInline(token.tokens)
    const href = String(token.href)
    if (!LINK_TARGET.test(href)) return text
    return `<a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer nofollow">${text}</a>`
  },
  image(token) {
    return escapeHtml(token.text)
  }
}

const markdown = new Marked({ renderer })

export const renderMarkdown = (text) => (text ? markdown.parse(String(text)) : '')
