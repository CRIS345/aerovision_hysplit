

from models.city_model import City
from fastapi import Query, Body
from models.department_model import Department
from fastapi import APIRouter, Depends, HTTPException
from services.http_client.http_client import HttpClient
from core.config import settings



router = APIRouter(prefix="/colombia")
http_client = HttpClient()

@router.get("/departments")
async def get_departments():
    try:
        response = await http_client.get(settings.API_COLOMBIA_URL + "/Department") 
    except Exception as e:
        
        raise HTTPException(status_code=500, detail=f"Error de conexión: {str(e)}")
        
    if response.status_code != 200:
        
        raise HTTPException(status_code=response.status_code, detail="Error al obtener los departamentos")
        
    data = response.json()
    departments = [Department.model_validate(dep).model_dump() for dep in data]
    
    return {'status': 'success', 'status_code': 200, 'response': departments}



@router.get("/cities")
async def get_cities(id:int = Query(...)):
   
    try:
        response = await http_client.get(settings.API_COLOMBIA_URL + "/Department/" + str(id) + "/cities") 
    except Exception as e:
       
        raise HTTPException(status_code=500, detail=f"Error de conexión: {str(e)}")
        
    if response.status_code != 200:
     
        raise HTTPException(status_code=response.status_code, detail="Error al obtener las ciudades")
        
 
    data = response.json()
    cities = [City.model_validate(city).model_dump() for city in data]
    
        
    return {'status': 'success', 'status_code': 200, 'response': cities}