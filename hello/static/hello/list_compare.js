(() => {
    'use strict';
    const panel = document.getElementById('list-compare');
    if (!panel) return;

    const field = name => panel.querySelector('#compare-' + name);
    const inputA = field('input-a');
    const inputB = field('input-b');
    const both = field('both');
    const onlyA = field('only-a');
    const onlyB = field('only-b');
    const status = field('status');

    // Keep the first occurrence and the source order; never coerce IDs to numbers.
    const parseList = value => new Set(value.split(/\r?\n/).map(line => line.trim()).filter(Boolean));

    function compare() {
        const a = parseList(inputA.value);
        const b = parseList(inputB.value);
        const common = [];
        const aOnly = [];
        const bOnly = [];
        for (const item of a) (b.has(item) ? common : aOnly).push(item);
        for (const item of b) if (!a.has(item)) bOnly.push(item);

        both.value = common.join('\n');
        onlyA.value = aOnly.join('\n');
        onlyB.value = bOnly.join('\n');
        status.textContent = '比对完成：A ' + a.size + ' 条，B ' + b.size + ' 条；共同 ' + common.length
            + ' 条，A 独有 ' + aOnly.length + ' 条，B 独有 ' + bOnly.length + ' 条。';
    }

    field('run').addEventListener('click', compare);
    field('clear').addEventListener('click', () => {
        for (const item of [inputA, inputB, both, onlyA, onlyB]) item.value = '';
        status.textContent = '已清空。';
        inputA.focus();
    });
    for (const input of [inputA, inputB]) {
        input.addEventListener('keydown', event => {
            if (!event.isComposing && (event.ctrlKey || event.metaKey) && event.key === 'Enter') {
                event.preventDefault();
                compare();
            }
        });
    }
})();
