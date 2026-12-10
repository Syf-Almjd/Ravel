import { Marked } from 'marked'

// Turns a chat message written in Markdown into HTML that is safe to put on the page.
// A message is text from a model or a user, so nothing in it may become markup of its own.
// Every piece of text the renderer writes is escaped here, whatever the Markdown reader made of it:
// HTML in the message is shown as text, a link is kept only when it goes to a web or mail address,
// an image is shown as its description, so that reading a message never makes a request,
// and a task list's boxes are shown as [ ] and [x].
// Then the output is checked: if it holds any markup other than what this renderer writes,
// the whole message is shown as plain text instead.

const escapeHtml = (text) =>
  String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')

const LINK_TARGET = /^(https?:\/\/|mailto:)/i
const LANGUAGE = /^[\w-]+$/

const renderer = {
  text(token) {
    return token.tokens ? this.parser.parseInline(token.tokens) : escapeHtml(token.text)
  },
  html(token) {
    return escapeHtml(token.text)
  },
  codespan(token) {
    return `<code>${escapeHtml(token.text)}</code>`
  },
  code(token) {
    const lang = (token.lang || '').split(/\s/)[0]
    const attribute = LANGUAGE.test(lang) ? ` class="language-${lang}"` : ''
    return `<pre><code${attribute}>${escapeHtml(token.text.replace(/\n$/, '') + '\n')}</code></pre>\n`
  },
  checkbox(token) {
    return token.checked ? '[x] ' : '[ ] '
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

// Each tag the renderer above writes, with the only attributes it writes.
const RENDERER_TAG = new RegExp(
  '<(?:/?(?:p|strong|em|del|code|pre|ul|ol|li|blockquote|h[1-6]|table|thead|tbody|tr|th|td|a)|br|hr' +
    '|ol start="\\d+"|(?:th|td) align="(?:left|center|right)"|code class="language-[\\w-]+"' +
    '|a href="(?:https?://|mailto:)[^"<>]*" target="_blank" rel="noopener noreferrer nofollow")>',
  'gi'
)

// Whether HTML holds no markup but the renderer's. Text is escaped, so any other "<" is something that got through.
export const onlyRendererMarkup = (html) => !html.replace(RENDERER_TAG, '').includes('<')

export const renderMarkdown = (text) => {
  if (!text) return ''
  const html = markdown.parse(String(text))
  return onlyRendererMarkup(html) ? html : `<p>${escapeHtml(text)}</p>`
}
