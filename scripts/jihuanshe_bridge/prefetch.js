// 只决定预取顺序。Python 仍会独立检查完整性、版本、品相和日版最低价。
async function prefetch(first,extra,deadline){
  const last=Number(first.last_page),total=Number(first.total);
  if(first.current_page!==1||!Number.isInteger(last)||last<1||last>100||
     !Number.isSafeInteger(total)||total<0)return;

  // 首页外最多五轮，单轮最多五项。超时不接续新一轮，也不接纳迟到的结果。
  let remaining=5;
  async function batch(read,ids){
    const ms=deadline-Date.now();
    if(ms<=0||remaining--<=0)throw new Error('budget');
    if(typeof setTimeout!=='function'||typeof clearTimeout!=='function')return read(ids);
    let timer;
    try{
      return await Promise.race([read(ids),new Promise((_,reject)=>{
        timer=setTimeout(()=>reject(new Error('budget')),ms);
      })]);
    }finally{
      clearTimeout(timer);
    }
  }

  for(let start=2;start<=last;start+=5){
    const ids=[];
    for(let i=start;i<=last&&i<start+5;i++)ids.push(i);
    const pages=await batch(readPages,ids);
    if(pages.some((p,i)=>p.current_page!==ids[i]||Number(p.last_page)!==last||
        Number(p.total)!==total))return;
    extra.prefetched_pages.push(...pages);
  }
  const pages=[first,...extra.prefetched_pages];
  if(pages.reduce((n,p)=>n+p.entries.length,0)!==total)return;
  const lower=new Map();
  for(const page of pages){
    for(const row of page.entries.concat(page.pinned_entries)){
      if(Number(row.card_version_id)!==input.card_version_id)return;
      if(!(Number(row.quantity)>0))continue;
      const id=Number(row.seller_user_id),price=Number(row.min_price);
      if(!Number.isSafeInteger(id)||id<=0||row.min_price==null||row.min_price===''||
          !Number.isFinite(price)||price<0)return;
      lower.set(id,Math.min(price,lower.has(id)?lower.get(id):Infinity));
    }
  }
  const sellers=Array.from(lower.keys()).sort((a,b)=>lower.get(a)-lower.get(b));
  let cutoff=Infinity;
  for(let i=0;i<sellers.length;i+=5){
    const ids=sellers.slice(i,i+5).filter(id=>lower.get(id)<cutoff);
    if(!ids.length)return;
    const details=await batch(readSellers,ids);
    extra.prefetched_sellers.push(...details);
    // 含“日”即保守收窄预取范围，疑似日版或有损出品导致的缺口由调用方补齐。
    for(const seller of details){
      for(const item of seller.products.concat(seller.default_product||[])){
        const note=item.remark_only==null?item.remark:item.remark_only;
        if(String(note||'').normalize('NFKC').includes('日')){
          const price=Number(item.price);
          if(!Number.isFinite(price)||price<0)return;
          cutoff=Math.min(cutoff,price);
        }
      }
    }
  }
}
