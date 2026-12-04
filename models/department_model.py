from pydantic import BaseModel
from pydantic import Field
class CityCapital(BaseModel):
    id:int
    name:str
    description:str | None = None
    population:int | None = None

class Department(BaseModel):
    id: int
    name: str
    population:int | None = None
    cityCapital:CityCapital
