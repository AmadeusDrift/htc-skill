"""POD numbering: infer minimum width from a terminal SKU numeric sample."""
import re

def sku_rule(sku_format, last_used):
    sample=str(sku_format).strip()
    last_text=str(last_used).strip()
    if not sample: raise ValueError('Missing SKU format')
    if not re.fullmatch(r'\d+',last_text): raise ValueError('Missing or invalid last-used SKU sequence')
    match=re.search(r'(\d+)$',sample)
    if match:
        prefix=sample[:match.start()]
        if not prefix: raise ValueError('SKU format requires a prefix')
        width=len(match.group())
    else:
        prefix=sample if sample.endswith(('-', '_', '.')) else sample+'-'
        width=max(5,len(last_text))
    return prefix,width,int(last_text)

def next_skus(sku_format,last_used,count):
    prefix,width,last=sku_rule(sku_format,last_used)
    if count<0: raise ValueError('Negative quantity')
    return [f'{prefix}{seq:0{width}d}' for seq in range(last+1,last+count+1)]

if __name__=='__main__':
    assert next_skus('HUNI-FLPH2030-JIT-00001','00819',2)==['HUNI-FLPH2030-JIT-00820','HUNI-FLPH2030-JIT-00821']
    assert next_skus('HUVT.MP-18Y-JIT-001','058',1)==['HUVT.MP-18Y-JIT-059']
    assert next_skus('TEST-00001','99999',1)==['TEST-100000']
    assert next_skus('TEST-','0',1)==['TEST-00001']
    print('SKU padding checks passed')
