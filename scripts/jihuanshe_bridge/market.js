(function(){
  const input=__INPUT__,request=require('api/cloud.js').cloudRequest;
  const state=globalThis.__codexJhsFastProbe={status:'pending'};
  /*listings*/
  /*listing-details*/
  /*prefetch*/

  async function run(){
    if(input.seller_ids)return {sellers:await readSellers(input.seller_ids)};
    const deadline=Date.now()+3200;
    const pages=await readPages(input.pages);
    if(!input.prefetch)return {pages};
    const extra={prefetched_pages:[],prefetched_sellers:[]};
    try{
      await prefetch(pages[0],extra,deadline);
    }catch(_){
      // 预取失败不影响已完成的整批，缺失部分仍可逐批读取。
    }
    return {pages,...extra};
  }
  async function boundedRun(){
    if(!input.optional_batch||typeof setTimeout!=='function'||typeof clearTimeout!=='function')return run();
    let timer;
    try{
      return await Promise.race([run(),new Promise((_,reject)=>{
        timer=setTimeout(()=>reject(new Error('batch deadline')),2500);
      })]);
    }finally{
      clearTimeout(timer);
    }
  }
  boundedRun().then(data=>Object.assign(state,data,{status:'done'}))
    .catch(()=>Object.assign(state,{status:'error'}));
  return JSON.stringify({status:'started'});
})()
