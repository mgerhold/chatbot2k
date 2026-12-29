// Positions in code: the server's `[line, column]` (from 1, columns in code points, like the lexer's) as offsets
// (UTF-16, like CodeMirror's), and the smallest change between two texts.

// A function `(line, column) => offset` for `text`.
export function positionIndex(text) {
    const lineStarts = [0];
    for (let i = 0; i < text.length; i += 1) {
        if (text[i] === "\n") {
            lineStarts.push(i + 1);
        }
    }
    return (line, column) => {
        if (line > lineStarts.length) {
            return text.length;
        }
        let index = lineStarts[Math.max(0, line - 1)];
        for (let current = 1; current < column && index < text.length && text[index] !== "\n"; current += 1) {
            index += text.codePointAt(index) > 0xffff ? 2 : 1;
        }
        return index;
    };
}

// The smallest change that turns `before` into `after`: `{ from, to, insert }` (so the cursor, the undo history and
// positions known for `before` survive).
export function difference(before, after) {
    let start = 0;
    const shorter = Math.min(before.length, after.length);
    while (start < shorter && before[start] === after[start]) {
        start += 1;
    }
    let end = 0;
    while (end < shorter - start && before[before.length - 1 - end] === after[after.length - 1 - end]) {
        end += 1;
    }
    return { from: start, to: before.length - end, insert: after.slice(start, after.length - end) };
}
