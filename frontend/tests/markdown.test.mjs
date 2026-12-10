import assert from 'node:assert/strict'
import { test } from 'node:test'

import { Renderer } from 'marked'

import { onlyRendererMarkup, renderMarkdown } from '../app/utils/markdown.js'

// Every tag in the output has to be one the renderer writes for Markdown, with only the attributes it writes.
// Text from the message is escaped, so a "<" in the output can only come from the renderer.
const PLAIN = new Set(['p', 'strong', 'em', 'del', 'code', 'pre', 'ul', 'ol', 'li', 'blockquote', 'br', 'hr',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'table', 'thead', 'tbody', 'tr', 'th', 'td'])
const LINK = /^ href="(https?:\/\/|mailto:)[^"<>]*" target="_blank" rel="noopener noreferrer nofollow"$/
const CODE = /^( class="language-[\w-]+")?$/
const CELL = /^( align="(left|center|right)")?$/
const LIST = /^( start="\d+")?$/

const assertSafe = (out) => {
  for (const [tag, close, name, attributes] of out.matchAll(/<(\/?)([^\s>\/]*)([^>]*)>/g)) {
    if (close) continue
    if (name === 'a') assert.match(attributes, LINK, tag)
    else if (name === 'code') assert.match(attributes, CODE, tag)
    else if (name === 'th' || name === 'td') assert.match(attributes, CELL, tag)
    else if (name === 'ol') assert.match(attributes, LIST, tag)
    else assert.ok(PLAIN.has(name) && attributes === '', `unexpected markup ${tag} in ${out}`)
  }
  assert.equal((out.match(/</g) || []).length, (out.match(/<\/?[a-z0-9]+( [^>]*)?>/g) || []).length, out)
}

test('ordinary markdown is rendered', () => {
  assert.equal(renderMarkdown('**bold** and `code`').trim(), '<p><strong>bold</strong> and <code>code</code></p>')
  assert.match(renderMarkdown('# Title\n\n- one\n- two'), /<h1>Title<\/h1>\s*<ul>\s*<li>one<\/li>\s*<li>two<\/li>\s*<\/ul>/)
  assert.match(renderMarkdown('```js\nconst a = 1 < 2\n```'), /<pre><code class="language-js">const a = 1 &lt; 2\n<\/code><\/pre>/)
})

test('an empty message renders as nothing', () => {
  for (const empty of ['', null, undefined]) assert.equal(renderMarkdown(empty), '')
})

const HTML = [
  '<script>alert(1)</script>',
  '<img src=x onerror=alert(1)>',
  'text <img src=x onerror=alert(1)> text',
  '<svg onload=alert(1)>',
  '<iframe src="https://example.com"></iframe>',
  '<a href="javascript:alert(1)">x</a>',
  '<details open ontoggle=alert(1)>',
  '<div onclick="alert(1)">x</div>',
  '<style>body{display:none}</style>',
  '<base href="https://example.com/">',
  '<form action="https://example.com"><input name="q"></form>',
  '<!-- comment --><script>alert(1)</script>',
  '<ScRiPt>alert(1)</sCrIpT>',
  '- item <img src=x onerror=alert(1)>',
  '> quote <svg onload=alert(1)>',
  '| a |\n|---|\n| <img src=x onerror=alert(1)> |',
  '**<img src=x onerror=alert(1)>**'
]

for (const html of HTML) {
  test(`html in a message is shown as text: ${html.slice(0, 40)}`, () => {
    const out = renderMarkdown(html)
    assertSafe(out)
    assert.match(out, /&lt;/)
  })
}

const LINKS = [
  '[x](javascript:alert(1))',
  '[x](JaVaScRiPt:alert(1))',
  '[x](  javascript:alert(1))',
  '[x](java\tscript:alert(1))',
  '[x](&#106;avascript:alert(1))',
  '[x](data:text/html,<script>alert(1)</script>)',
  '[x](vbscript:msgbox(1))',
  '[x](file:///etc/hosts)',
  '[x](//example.com)',
  '[x](/relative)',
  '<javascript:alert(1)>',
  '[x]: javascript:alert(1)\n\n[x]',
  "[x](javascript:alert('https://example.com'))",
  '[x](x-mailto:someone@example.com)'
]

for (const link of LINKS) {
  test(`a link that is not to a web or mail address is not a link: ${link.slice(0, 40)}`, () => {
    const out = renderMarkdown(link)
    assert.doesNotMatch(out, /<a\b/i)
    assertSafe(out)
  })
}

test('a link to a web or mail address is kept, and opens apart from the app', () => {
  assert.equal(
    renderMarkdown('[site](https://example.com/a?b=1&c=2)').trim(),
    '<p><a href="https://example.com/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer nofollow">site</a></p>'
  )
  assert.match(renderMarkdown('[site](http://example.com)'), /<a href="http:\/\/example.com" /)
  assert.match(renderMarkdown('[mail](mailto:someone@example.com)'), /<a href="mailto:someone@example.com" /)
  assert.match(renderMarkdown('see https://example.com/page now'), /<a href="https:\/\/example.com\/page" target="_blank"/)
})

test('the scheme of a link is read whatever its case', () => {
  assert.match(renderMarkdown('[site](HTTPS://EXAMPLE.COM)'), /<a href="HTTPS:\/\/EXAMPLE.COM" /)
})

test('every character that could start or end markup is escaped', () => {
  assert.equal(renderMarkdown('<b>x</b>').trim(), '<p>&lt;b&gt;x&lt;/b&gt;</p>')
  assert.equal(renderMarkdown("![it's & \"so\"](https://example.com/p.png)").trim(), '<p>it&#39;s &amp; &quot;so&quot;</p>')
})

test('a quote in a link cannot close the attribute', () => {
  const out = renderMarkdown('[x](https://example.com/"onmouseover="alert(1))')
  assert.doesNotMatch(out, /\son\w+\s*=\s*"alert/)
  assert.doesNotMatch(out, /href="[^"]*"[^>]*\son/)
})

test('what follows a link address stays text', () => {
  const out = renderMarkdown('[x](https://example.com "t" onmouseover="alert(1)")')
  assertSafe(out)
  assert.match(out, /onmouseover=&quot;alert\(1\)&quot;/)
})

test('the text of a link is still rendered safely', () => {
  const out = renderMarkdown('[**bold** <img src=x onerror=alert(1)>](https://example.com)')
  assert.match(out, /<strong>bold<\/strong>/)
  assertSafe(out)
})

for (const image of ['![chart](https://example.com/p.png?q=secret)', '![x](javascript:alert(1))', '![a"b<c](https://example.com/p.png)', '[![x](https://example.com/p.png)](https://example.com)']) {
  test(`an image is shown as its description and nothing is loaded: ${image.slice(0, 40)}`, () => {
    const out = renderMarkdown(image)
    assert.doesNotMatch(out, /<img\b/i)
    assert.doesNotMatch(out, /p\.png/)
    assertSafe(out)
  })
}

test('the description of an image is escaped', () => {
  assert.equal(renderMarkdown('![a"b<c](https://example.com/p.png)').trim(), '<p>a&quot;b&lt;c</p>')
})

// After an inline <pre>, <code>, <kbd> or <script> the Markdown reader treats what follows as raw text.
// Whatever comes before it, and in whichever case, the rest of the message is still escaped.
const RAW_TAGS = ['pre', 'code', 'kbd', 'script', 'PRE', 'Code', 'KBD', 'ScRiPt', 'textarea', 'style', 'title',
  'xmp', 'noscript', 'iframe', 'a href="https://example.com"', 'code class="x"']
const PAYLOADS = ['<img/src=x onerror=alert(1)>', '<svg/onload=alert(1)>', '<img src=x onerror=alert(1)>']
const LAYOUTS = [
  (tag, payload) => `x <${tag}> ${payload}`,
  (tag, payload) => `<${tag}>${payload}`,
  (tag, payload) => `x <${tag}>\n\n${payload}`,
  (tag, payload) => `x <${tag}>\n\nmore text\n\n- ${payload}`,
  (tag, payload) => `x <${tag}>y</${tag}> ${payload}`,
  (tag, payload) => `- <${tag}> ${payload}`,
  (tag, payload) => `# <${tag}> ${payload}`,
  (tag, payload) => `> <${tag}> ${payload}`,
  (tag, payload) => `**<${tag}>** ${payload}`,
  (tag, payload) => `| a |\n|---|\n| <${tag}> ${payload} |`,
  (tag, payload) => `[<${tag}>](https://example.com) ${payload}`,
  (tag, payload) => `x <${tag}> [link](https://example.com) ${payload}`,
  (tag, payload) => `x <${tag}> \\${payload}`
]

for (const tag of RAW_TAGS) {
  test(`what follows an inline <${tag}> is still escaped`, () => {
    for (const layout of LAYOUTS) {
      for (const payload of PAYLOADS) {
        const message = layout(tag, payload)
        const out = renderMarkdown(message)
        assertSafe(out)
        assert.doesNotMatch(out, /<(img|svg|script|iframe|textarea|style|title|xmp|noscript|pre|kbd)\b/i, `${message} -> ${out}`)
      }
    }
  })
}

test('every leaf of text is escaped, in each kind of block', () => {
  const pieces = [
    '# h <b/x>', '## h <b/x>', '- l <b/x>', '1. l <b/x>', '3. l <b/x>', '> q <b/x>',
    '| <b/x> | b |\n|:--|:-:|\n| <i/c> | d |', '`<b/x>`', '```\n<b/x>\n```', '    <b/x>',
    '*<b/x>*', '~~<b/x>~~', '\\<b/x>', 'a  \n<b/x>'
  ]
  for (const piece of pieces) {
    const out = renderMarkdown(`x <code>\n\n${piece}`)
    assertSafe(out)
    assert.doesNotMatch(out, /<(b|i)\b/, `${piece} -> ${out}`)
  }
})

test('a task list is shown as text, without form fields', () => {
  const out = renderMarkdown('- [ ] open\n- [x] done')
  assertSafe(out)
  assert.doesNotMatch(out, /<input/i)
  assert.match(out, /\[ \] open/)
  assert.match(out, /\[x\] done/)
})

test('around what is escaped or left out, the rest of the markdown is kept', () => {
  const cases = [
    ['**b** x <code> <img/src=x onerror=1>', '<p><strong>b</strong> x &lt;code&gt; &lt;img/src=x onerror=1&gt;</p>\n'],
    ['**b** `<b>`', '<p><strong>b</strong> <code>&lt;b&gt;</code></p>\n'],
    ['[x](javascript:alert(1)) **b**', '<p>x <strong>b</strong></p>\n'],
    ['[x](javascript:alert(1)//https://example.com) **b**', '<p>x <strong>b</strong></p>\n'],
    ['- [ ] open\n- [x] done', '<ul>\n<li>[ ] open</li>\n<li>[x] done</li>\n</ul>\n']
  ]
  for (const [message, html] of cases) {
    assert.equal(renderMarkdown(message), html, message)
  }
})

test('a code block names only a plain language', () => {
  assert.match(renderMarkdown('```c++\nx\n```'), /<pre><code>x\n<\/code><\/pre>/)
  for (const lang of ['"onmouseover=alert(1)', 'js"><img/src=x>', "a'b"]) {
    const out = renderMarkdown('```' + lang + '\nx\n```')
    assertSafe(out)
  }
})

test('a link title is left out', () => {
  const out = renderMarkdown('[x](https://example.com "a title")')
  assert.doesNotMatch(out, /title=/)
  assertSafe(out)
})

test('the output check accepts only the markup the renderer writes', () => {
  for (const html of ['<p>a &lt;b&gt;</p>\n', '<ol start="3">\n<li>x</li>\n</ol>\n', '<td align="center">x</td>',
    '<pre><code class="language-js">x</code></pre>', '<a href="https://e.com" target="_blank" rel="noopener noreferrer nofollow">e</a>']) {
    assert.equal(onlyRendererMarkup(html), true, html)
  }
  for (const html of ['<p><img src=x onerror=alert(1)></p>', '<p>a</p><!-- c -->', '<a href="javascript:x" target="_blank" rel="noopener noreferrer nofollow">e</a>',
    '<a href="https://e.com">e</a>', '<p class="x">a</p>', '<td align="justify">x</td>', '<code class="language-a b">x</code>', '<input type="checkbox">', '<p>a<</p>']) {
    assert.equal(onlyRendererMarkup(html), false, html)
  }
})


// The pieces this file leaves to the Markdown reader (paragraphs, bold, headings and so on) are checked too:
// if one of them writes markup the renderer doesn't, as a new version of the reader might, the message is plain text.
for (const [piece, written] of [
  ['strong', '<strong onmouseover="alert(1)">bold</strong>'],
  ['paragraph', '<p><img src=x onerror=alert(1)></p>\n']
]) {
  test(`when the reader's ${piece} writes other markup, the whole message is shown as plain text`, (t) => {
    const reader = t.mock.method(Renderer.prototype, piece, () => written)
    assert.equal(renderMarkdown('**bold** & <b>x</b>'), '<p>**bold** &amp; &lt;b&gt;x&lt;/b&gt;</p>')
    assert.ok(reader.mock.callCount() > 0)
  })
}
