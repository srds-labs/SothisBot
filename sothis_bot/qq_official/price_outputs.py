"""Formatting only. Matching, currencies, sessions and price collection remain upstream."""
from .output_templates import present

def rarity_prompt(name_jp,groups):
    lines=[str(present('price.rarity_header',{'name':name_jp}))]
    for index,(rarity,versions) in enumerate(groups.items(),1):
        numbers='、'.join(dict.fromkeys(v.model_number or str(present('price.number_unknown')) for v in versions))
        lines.append(str(present('price.rarity_row',{'index':index,'rarity':rarity,'versions':numbers})))
    hint = str(present('price.rarity_hint'))
    if present('price.prompt').mode == 'markdown':
        lines = lines[:1]
    return present('price.prompt', {'body': '\n'.join(lines),
        'heading': lines[0], 'options': '\n'.join(lines[1:]), 'hint': hint})

def format_comparison(name_jp,rarity,rows):
    markdown = present('price.result').mode == 'markdown'
    header=str(present('price.heading',{'name':name_jp,'rarity':rarity}))
    pages=[];text=header;blocks=[]
    def page():
        return present('price.result', {'body': text.rstrip(), 'heading': header, 'versions': ''.join(blocks).rstrip()})
    for row in rows:
        version = row.model_number or str(present('price.number_unknown'))
        if row.name != name_jp:
            version += f' | {row.name}'
        heading = present('price.version', {'version': version, 'rarity': rarity})
        buyback = present('price.cardrush', {'value': f'{row.price:,} 円'})
        block = present('price.version_block', {'version': heading, 'buyback': buyback})
        if not markdown and len(text)+len(block)>2800 and text!=header:
            pages.append(page());text=header;blocks=[]
        text+=block
        blocks.append(str(block))
    if text!=header: pages.append(page())
    return pages
